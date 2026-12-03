"""Независимые профили задач поверх общего автономного агента; без отправки тестов."""
import argparse
from dataclasses import replace
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
import time
import uuid
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]

from core import BaselineError
from local_agent import MAX_TEXT, ReplayClient, resolve_skill_catalog, skill_catalog
from task_agent import AUTONOMOUS_INSTRUCTIONS, contract_for, discover_task, run_task, write_json


def load_config(profile_dir):
    profile_dir = Path(profile_dir).resolve()
    config = json.loads((profile_dir/'config.json').read_text(encoding='utf-8'))
    fields = {'schema_version', 'task_id', 'materials_dir', 'model', 'temperature',
              'shared_skills', 'max_model_calls', 'turns_per_program', 'max_tokens',
              'program_timeout', 'max_input_bytes'}
    if (not isinstance(config, dict) or not fields.issubset(config)
            or set(config)-fields-{'programs','tools_file','api_min_interval','rate_limit_retries'}):
        raise BaselineError('Поля config.json не соответствуют схеме профиля')
    bounds = {'task_id': (1, 10), 'max_model_calls': (1, 300),
              'turns_per_program': (1, 30), 'max_tokens': (128, 8192),
              'max_input_bytes': (1, MAX_TEXT)}
    if type(config['schema_version']) is not int or config['schema_version'] != 1:
        raise BaselineError('Неизвестная версия профиля')
    if not isinstance(config['shared_skills'], list):
        raise BaselineError('shared_skills должен быть списком имён')
    interval=config.get('api_min_interval',0)
    retries=config.get('rate_limit_retries',0)
    if type(interval) not in (int,float) or not 0 <= interval <= 60:
        raise BaselineError('api_min_interval: 0..60 секунд')
    if type(retries) is not int or not 0 <= retries <= 10:
        raise BaselineError('rate_limit_retries: целое 0..10')
    if 'programs' in config:
        programs=config['programs']
        if (not isinstance(programs,list) or not programs
                or any(type(value) is not int or value < 1 for value in programs)
                or len(programs) != len(set(programs))):
            raise BaselineError('programs должен содержать разные положительные номера программ')
    for name, (low, high) in bounds.items():
        if type(config[name]) is not int or not low <= config[name] <= high:
            raise BaselineError(f'Поле {name}: требуется целое {low}..{high}')
    for name, low, high in [('temperature', 0, 2), ('program_timeout', 0, 10)]:
        value = config[name]
        if type(value) not in (int, float) or not low <= value <= high:
            raise BaselineError(f'Некорректное поле {name}')
    if config['program_timeout'] == 0:
        raise BaselineError('program_timeout должен быть положительным')
    if not isinstance(config['model'], str) or not config['model'].strip():
        raise BaselineError('Не задана модель')
    if not isinstance(config['materials_dir'], str) or not config['materials_dir']:
        raise BaselineError('Не задан materials_dir')
    if 'tools_file' in config:
        name=config['tools_file']
        if not isinstance(name,str):
            raise BaselineError('tools_file должен указывать Python-модуль профиля')
        module_path=(profile_dir/name).resolve()
        if (not module_path.is_relative_to(profile_dir) or module_path.suffix!='.py'
                or not module_path.is_file()):
            raise BaselineError('tools_file должен находиться внутри профиля и иметь расширение .py')
    config['materials_dir'] = str((profile_dir/config['materials_dir']).resolve())
    return config


def profile_material(profile_dir):
    profile_dir = Path(profile_dir).resolve()
    config = load_config(profile_dir)
    catalog = resolve_skill_catalog(profile_dir/'skills', config['shared_skills'])
    prompt = (profile_dir/'prompt.md').read_text(encoding='utf-8')
    instructions = AUTONOMOUS_INSTRUCTIONS + '\n' + prompt
    targets = discover_task(config['materials_dir'],config.get('programs'))
    if any(t.problem_id != config['task_id'] for t in targets):
        raise BaselineError('Номер задачи в материалах не совпадает с task_id')
    return config, catalog, instructions, targets


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_api_detail(error, key):
    text=str(error)
    if key:
        text=text.replace(key,'[REDACTED]')
    text=re.sub(r'hc_[A-Za-z0-9]+|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+','[REDACTED]',text)
    text=re.sub(r'https?://\S+','[URL]',text)
    text=re.sub(r'Bearer\s+\S+','Bearer [REDACTED]',text,flags=re.IGNORECASE)
    return text[:1200]


def freeze_profile(profile_dir, run_dir, config, catalog, instructions):
    """Снимок содержит именно те тексты, которые будут переданы модели."""
    snapshot = run_dir/'profile'
    snapshot.mkdir()
    frozen_config=dict(config)
    if 'tools_file' in config:
        (snapshot/'tools.py').write_bytes((Path(profile_dir)/config['tools_file']).read_bytes())
        frozen_config['tools_file']='tools.py'
    write_json(snapshot/'config.json', frozen_config)
    (snapshot/'prompt.md').write_text(instructions, encoding='utf-8')
    for name, skill in catalog.items():
        target = snapshot/'skills'/name/'SKILL.md'
        target.parent.mkdir(parents=True)
        target.write_text(f'---\nname: {name}\ndescription: {skill["description"]}\n---\n'
                          + skill['body'], encoding='utf-8')
    files = [p for p in snapshot.rglob('*') if p.is_file()]
    write_json(run_dir/'profile-manifest.json', {
        'schema_version': 1, 'profile_dir': str(Path(profile_dir).resolve()),
        'task_id': config['task_id'],
        'files': {str(p.relative_to(run_dir)): sha256(p) for p in files},
    })


def read_frozen_profile(profile_dir, run_dir):
    manifest = json.loads((run_dir/'profile-manifest.json').read_text(encoding='utf-8'))
    if manifest['profile_dir'] != str(Path(profile_dir).resolve()):
        raise BaselineError('Запуск принадлежит другому профилю')
    actual = {str(p.relative_to(run_dir)) for p in (run_dir/'profile').rglob('*') if p.is_file()}
    if actual != set(manifest['files']):
        raise BaselineError('Состав снимка профиля изменён; используйте новый запуск')
    for name, expected in manifest['files'].items():
        path = (run_dir/name).resolve()
        if not path.is_relative_to(run_dir.resolve()) or not path.is_file() or sha256(path) != expected:
            raise BaselineError('Снимок профиля изменён; используйте новый запуск')
    snapshot = run_dir/'profile'
    config = load_config(snapshot)
    if config['task_id'] != manifest['task_id']:
        raise BaselineError('Номер задачи в снимке не совпадает с манифестом')
    catalog = skill_catalog(snapshot/'skills')
    instructions = (snapshot/'prompt.md').read_text(encoding='utf-8')
    return config, catalog, instructions


def load_profile_tools(snapshot, config):
    if 'tools_file' not in config:
        return None
    path=(snapshot/config['tools_file']).resolve()
    name='fkn_profile_tools_'+hashlib.sha256(str(path).encode()).hexdigest()[:16]
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    previous=sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode=True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode=previous
    from local_agent import LocalTools
    cls=getattr(module,'Tools',None)
    if not isinstance(cls,type) or not issubclass(cls,LocalTools):
        raise BaselineError('Модуль tools_file должен экспортировать класс Tools(LocalTools)')
    return cls


def start_profile(profile_dir, config, catalog, instructions, client_factory,
                  resume=None, max_model_calls=None, progress=None, model_record=None, on_run=None):
    profile_dir = Path(profile_dir).resolve()
    runs = profile_dir/'.runs'
    if max_model_calls is not None and (type(max_model_calls) is not int or not 1 <= max_model_calls <= 300):
        raise BaselineError('Бюджет: 1..300 обращений к модели')
    if resume:
        run_dir = (runs/resume).resolve()
        if run_dir.parent != runs.resolve():
            raise BaselineError('Продолжать можно только собственный запуск из .runs/')
        config, catalog, instructions = read_frozen_profile(profile_dir, run_dir)
        if max_model_calls is None and (run_dir/'task.json').is_file():
            previous = json.loads((run_dir/'task.json').read_text(encoding='utf-8'))
            max_model_calls = previous['limits']['max_model_calls']
    else:
        if max_model_calls is not None:
            config = dict(config, max_model_calls=max_model_calls)
        run_dir = runs/uuid.uuid4().hex
        run_dir.mkdir(parents=True)
        freeze_profile(profile_dir, run_dir, config, catalog, instructions)
        config,catalog,instructions=read_frozen_profile(profile_dir,run_dir)
    tools_factory=load_profile_tools(run_dir/'profile',config)
    if on_run is not None:
        on_run(run_dir)
    state = run_task(
        config['materials_dir'], run_dir, client_factory,
        max_calls=config['max_model_calls'] if max_model_calls is None else max_model_calls,
        turns_per_program=config['turns_per_program'], max_tokens=config['max_tokens'],
        timeout=config['program_timeout'], max_input_bytes=config['max_input_bytes'],
        resume=bool(resume), progress=progress, model_record=model_record,
        skills_dir=run_dir/'profile/skills', shared_skills=[], instructions=instructions,
        wrong_ids=config.get('programs'),
        tools_factory=tools_factory,
    )
    return run_dir, state


def main(profile_dir=None, argv=None, *, on_run=None, on_result=None):
    parser = argparse.ArgumentParser(description='Автономный Qwen с отдельным профилем задачи')
    if profile_dir is None:
        parser.add_argument('--task', type=int, choices=range(1, 11), required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect', action='store_true', help='Проверить профиль без модели и исполнения программ')
    mode.add_argument('--model-api', action='store_true', help='Запустить автономный поиск через API Qwen')
    mode.add_argument('--replay-dir', help='Исполнить сохранённые ответы <пара>.json без сети')
    parser.add_argument('--resume', help='ID собственного запуска из .runs/; используется его снимок настроек')
    parser.add_argument('--max-model-calls', type=int, help='Изменить общий бюджет вызовов, в том числе при продолжении')
    args = parser.parse_args(argv)
    profile_dir = Path(profile_dir) if profile_dir is not None else HERE.parent/'profiles'/f'task_{args.task}'
    try:
        if args.resume:
            run_dir = (profile_dir/'.runs'/args.resume).resolve()
            if run_dir.parent != (profile_dir/'.runs').resolve():
                raise BaselineError('Запуск должен находиться в .runs/ этого профиля')
            config, catalog, instructions = read_frozen_profile(profile_dir, run_dir)
            targets = discover_task(config['materials_dir'],config.get('programs'))
        else:
            config, catalog, instructions, targets = profile_material(profile_dir)
        if args.max_model_calls is not None and not 1 <= args.max_model_calls <= 300:
            raise BaselineError('Бюджет: 1..300 обращений к модели')
        if args.inspect:
            print(json.dumps({'profile': str(profile_dir.resolve()), 'config': config,
                              'programs': [t.pair for t in targets],
                              'adapter': contract_for(targets[0].statement),
                              'available_skills': {n: s['description'] for n, s in catalog.items()},
                              'scope': 'local_only'}, ensure_ascii=False, indent=2))
            return 0
        api_record = None
        if args.replay_dir:
            replay_dir = Path(args.replay_dir).resolve()

            def client_factory(target):
                return ReplayClient(replay_dir/f'{target.pair}.json')
        else:
            from api import ApiSettings, OpenAIChatClient
            settings = replace(ApiSettings.from_environment(ROOT), model=config['model'], max_attempts=1)
            if urlsplit(settings.endpoint).path.rstrip('/') not in (
                    '/v1/chat/completions', '/api/v1/chat/completions'):
                raise BaselineError('Разрешён только совместимый API chat/completions')
            api_record = dict(settings.public_record(), temperature=config['temperature'])
            next_request_at=0.0

            class ProfileClient:
                def complete(self, messages, max_tokens):
                    nonlocal next_request_at
                    delay=next_request_at-time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                    next_request_at=time.monotonic()+config.get('api_min_interval',0)
                    try:
                        return OpenAIChatClient(settings).complete(
                            messages, max_tokens=max_tokens, temperature=config['temperature'])
                    except Exception as error:
                        detail=safe_api_detail(error,settings.api_key)
                        classification=re.search(r'"code"\s*:\s*"(insufficient_quota|rate_limit_exceeded)"',detail)
                        if classification:
                            error.api_error_code=classification[1]
                        record={'timestamp':time.time(),'detail':detail,
                                'input_chars':sum(len(m['content']) for m in messages),
                                'max_tokens':max_tokens}
                        path=profile_dir/'.runs/api-errors.jsonl'
                        with path.open('a',encoding='utf-8') as stream:
                            stream.write(json.dumps(record,ensure_ascii=False)+'\n')
                        raise

            def client_factory(target):
                return ProfileClient()

        def progress(value):
            print(json.dumps(value, ensure_ascii=False), flush=True)

        run_dir, state = start_profile(
            profile_dir, config, catalog, instructions, client_factory,
            resume=args.resume, max_model_calls=args.max_model_calls,
            progress=progress, model_record=api_record,
            on_run=on_run,
        )
        retries=[]
        while state['status']=='execution_error' and len(retries)<config.get('rate_limit_retries',0):
            failed=[entry for entry in state['programs'].values()
                    if entry['status']=='execution_error' and entry.get('http_status')==429
                    and entry.get('api_error_code')!='insufficient_quota']
            if not failed or state['model_calls']>=state['limits']['max_model_calls']:
                break
            delay=max(entry.get('retry_after_seconds',60) for entry in failed)
            retries.append({'after_model_calls':state['model_calls'],'retry_after_seconds':delay})
            write_json(run_dir/'rate-limit-retries.json',retries)
            progress({'status':'waiting_rate_limit','retry_after_seconds':delay,'run_dir':str(run_dir)})
            remaining=delay
            while remaining > 0:
                time.sleep(min(30,remaining));remaining-=min(30,remaining)
            run_dir,state=start_profile(
                profile_dir,config,catalog,instructions,client_factory,
                resume=run_dir.name,max_model_calls=state['limits']['max_model_calls'],
                progress=progress,model_record=api_record,on_run=on_run)
        if on_result is not None:
            on_result(run_dir,state)
        print(json.dumps({'run_dir': str(run_dir), 'status': state['status'],
                          'model_calls': state['model_calls'], 'programs': state['programs']},
                         ensure_ascii=False, indent=2))
        return 0 if state['status'] == 'complete' else 2
    except (BaselineError, ValueError, OSError, KeyError) as error:
        print(f'Ошибка профиля: {error}', file=sys.stderr)
        return 1
