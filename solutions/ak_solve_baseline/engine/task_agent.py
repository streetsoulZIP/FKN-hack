"""Автономная обработка локального комплекта, без отправки результатов."""
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from core import BaselineError, SUPPORTED_SUFFIXES
from local_agent import (HERE, ROOT, MAX_TEXT, LocalTools, ReplayClient, local_target,
                         run_session, resolve_skill_catalog)


AUTONOMOUS_INSTRUCTIONS = """Самостоятельно найди один допустимый тестовый вход для этой программы.
Не используй готовые тесты из других запусков: доступны только условие, эталон,
проверяемый исходник и каталог скиллов. Выбери скиллы и объясни выбор по коду.
Сам извлеки ограничения и предпосылки алгоритма. Начни с граничных размеров,
выведенных из условия, и минимального нетривиального действия; конкретные числа,
имена, структуру и запросы придумай сам. Затем проверяй структурные гипотезы.
Пример из условия не заменяет поиск. Если один вход не сработал, измени гипотезу,
а не перебирай однотипные вариации без причины. Не повторяй уже проверенные входы.
Используй run_pair: он уже проверяет допустимость, отдельный вызов validate_input
нужен только при сомнении в формате. В разных правильных ответах ошибки нет.
После confirmed=true система сама повторно проверит и сохранит ровно один вход.
Если повторная проверка не подтвердила результат, продолжай поиск.
Без результата заверши с точным описанием проверенных гипотез и ограничений;
не объявляй успех. Неизвестный контракт и timeout не являются подтверждением.
Никаких запросов к платформе, публикаций и действий за пределами инструментов.
"""


def discover_task(directory, wrong_ids=None):
    directory = Path(directory).resolve()
    references = [p for p in directory.iterdir()
                  if p.is_file() and p.suffix in SUPPORTED_SUFFIXES
                  and re.fullmatch(r'[1-9][0-9]*-correct', p.stem)]
    if len(references) != 1:
        raise BaselineError('В комплекте нужен ровно один <номер>-correct.py/cpp')
    problem = int(references[0].stem.split('-')[0])
    ids = []
    for path in directory.iterdir():
        if not path.is_file() or path.suffix not in SUPPORTED_SUFFIXES:
            continue
        match = re.fullmatch(rf'{problem}-([1-9][0-9]*)', path.stem)
        if match:
            ids.append(int(match[1]))
    if not ids or len(set(ids)) != len(ids):
        raise BaselineError('Проверяемые программы отсутствуют или их номера неоднозначны')
    if wrong_ids is not None:
        if (not isinstance(wrong_ids,list) or not wrong_ids
                or any(type(wrong) is not int or wrong < 1 for wrong in wrong_ids)
                or len(wrong_ids) != len(set(wrong_ids))):
            raise BaselineError('Список программ должен содержать разные положительные номера')
        if not set(wrong_ids).issubset(ids):
            raise BaselineError('В материалах нет всех выбранных программ')
        ids=[wrong for wrong in ids if wrong in wrong_ids]
    return [local_target(directory, problem, wrong) for wrong in sorted(ids)]


def contract_for(statement):
    """Номер файла не доказывает совместимость валидатора с новым условием."""
    digest = hashlib.sha256(statement.read_bytes()).hexdigest()
    payload = json.loads((HERE/'contracts.json').read_text())
    matches = [c['adapter'] for c in payload['contracts'] if c['statement_sha256'] == digest]
    return matches[0] if len(matches) == 1 else None


def write_json(path, payload):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2)+'\n')
    temporary.replace(path)


def safe_error(error):
    result={'error_type':type(error).__name__}
    current=error
    seen=set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code=getattr(current,'code',None)
        if isinstance(code,int):
            result['http_status']=code
        service_code=getattr(current,'api_error_code',None)
        if service_code in ('insufficient_quota','rate_limit_exceeded'):
            result['api_error_code']=service_code
        headers=getattr(current,'headers',None)
        if headers and headers.get('Retry-After','').isdigit():
            result['retry_after_seconds']=int(headers['Retry-After'])
        result['cause_type']=type(current).__name__
        current=current.__cause__
    return result


@contextmanager
def task_lock(directory):
    # ОС освобождает блокировку после остановки процесса. Файл остаётся на месте,
    # чтобы все исполнители блокировали один и тот же объект.
    path = directory/'run.lock'
    path.touch(exist_ok=True)
    with path.open('r+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b' ')
            stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            lock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unlock = lambda: fcntl.flock(stream, fcntl.LOCK_UN)
        try:
            lock()
        except OSError as error:
            raise BaselineError('Этот запуск уже выполняется; копия не запущена') from error
        try:
            stream.seek(0)
            stream.truncate()
            stream.write((str(os.getpid())+'\n').encode('ascii'))
            stream.flush()
            yield
        finally:
            stream.seek(0)
            unlock()


class BudgetClient:
    def __init__(self, client, state, checkpoint, limit):
        self.client = client
        self.state = state
        self.checkpoint = checkpoint
        self.limit = limit

    def complete(self, messages, max_tokens=3072):
        if self.state['model_calls'] >= self.limit:
            raise BaselineError('Общий бюджет вызовов модели исчерпан')
        # Считаем и сохраняем попытку ДО HTTP-запроса, включая неудачные вызовы.
        self.state['model_calls'] += 1
        self.checkpoint()
        return self.client.complete(messages, max_tokens=max_tokens)


def export_candidate(run_dir, pair_dir, target, source_hashes):
    evidence_path = pair_dir/'evidence.json'
    candidate = pair_dir/f'{target.pair}.in'
    if not evidence_path.is_file() or not candidate.is_file():
        raise BaselineError('Не найдены доказательства сохранённого результата')
    evidence = json.loads(evidence_path.read_text())
    checks = evidence.get('checks', [])
    if (evidence.get('source_hashes') != source_hashes
            or evidence.get('pair') != target.pair
            or len(checks) != 2 or not all(c.get('confirmed') for c in checks)
            or hashlib.sha256(candidate.read_bytes()).hexdigest() != evidence.get('input_sha256')):
        raise BaselineError('Артефакты результата не прошли проверку целостности')
    output = run_dir/'candidates'
    output.mkdir(exist_ok=True)
    (output/candidate.name).write_bytes(candidate.read_bytes())
    write_json(output/f'{target.pair}.json', evidence)
    return str(output/candidate.name)


def run_task(task_dir, run_dir, client_factory, max_calls=30, turns_per_program=12,
             max_tokens=3072, timeout=2.0, resume=False, progress=None, model_record=None,
             skills_dir=None, shared_skills=None, instructions=None, max_input_bytes=MAX_TEXT,
             wrong_ids=None, tools_factory=None):
    if not 1 <= max_calls <= 300 or not 1 <= turns_per_program <= 30:
        raise BaselineError('Бюджет: 1..300 вызовов, 1..30 ходов на программу')
    if not 128 <= max_tokens <= 8192 or not 0 < timeout <= 10:
        raise BaselineError('Лимиты: 128..8192 токенов и 0..10 секунд на запуск')
    if not 1 <= max_input_bytes <= MAX_TEXT:
        raise BaselineError('Лимит входа: 1..131072 байт')
    profile_hash=None
    if (skills_dir is not None or shared_skills is not None
            or instructions is not None or max_input_bytes != MAX_TEXT):
        profile={'skills':resolve_skill_catalog(skills_dir,shared_skills),
                 'instructions':instructions,'max_input_bytes':max_input_bytes}
        profile_hash=hashlib.sha256(json.dumps(profile,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    targets = discover_task(task_dir,wrong_ids)
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    source_hashes = {t.pair: t.source_hashes() for t in targets}
    adapter = contract_for(targets[0].statement)
    with task_lock(run_dir):
        state_path = run_dir/'task.json'
        if resume:
            if not state_path.is_file():
                raise BaselineError('Нет журнала для продолжения')
            state = json.loads(state_path.read_text())
            if state['source_hashes'] != source_hashes or state['adapter'] != adapter:
                raise BaselineError('Условие, исходники или адаптер изменились; нужен новый запуск')
            if state.get('profile_sha256') != profile_hash:
                raise BaselineError('Скиллы или инструкции поиска изменились; нужен новый запуск')
            if max_calls < state['model_calls']:
                raise BaselineError('Общий бюджет меньше числа уже сделанных вызовов')
        else:
            if state_path.exists():
                raise BaselineError('Запуск уже существует; используйте --resume')
            state = {'schema_version': 1, 'scope': 'local_only',
                     'task_dir': str(Path(task_dir).resolve()), 'source_hashes': source_hashes,
                     'adapter': adapter, 'profile_sha256':profile_hash,
                     'model_calls': 0, 'status': 'running',
                     'programs': {t.pair: {'status': 'pending'} for t in targets}}
        def checkpoint():
            write_json(state_path, state)
        state['limits'] = {'max_model_calls': max_calls, 'turns_per_program': turns_per_program,
                           'max_tokens': max_tokens, 'program_timeout': timeout,
                           'max_input_bytes':max_input_bytes}
        if model_record is not None:
            state['model'] = model_record
        state['status'] = 'running'
        checkpoint()
        # Восстановление после потери процесса: готовый артефакт сохраняем,
        # незавершённую сессию не выдаём за завершённую и не дублируем молча.
        for target in targets:
            entry = state['programs'][target.pair]
            pair_dir = run_dir/'programs'/target.pair
            if entry['status'] == 'saved_locally':
                entry['candidate'] = export_candidate(run_dir, pair_dir, target, source_hashes[target.pair])
            elif entry['status']=='execution_error' and (pair_dir/'evidence.json').is_file():
                entry.update(status='saved_locally', candidate=export_candidate(
                    run_dir, pair_dir, target, source_hashes[target.pair]))
            elif entry['status'] == 'running':
                if (pair_dir/'evidence.json').is_file():
                    entry.update(status='saved_locally', candidate=export_candidate(
                        run_dir, pair_dir, target, source_hashes[target.pair]))
                else:
                    entry.update(status='interrupted', detail='Прошлая сессия прервана; автоматического повтора нет')
        if adapter is None:
            for entry in state['programs'].values():
                if entry['status'] == 'pending':
                    entry.update(status='validation_unsupported', detail='Условие не совпало ни с одним проверенным контрактом')
        checkpoint()
        for index, target in enumerate(targets):
            entry = state['programs'][target.pair]
            continue_session=(resume and entry['status']=='execution_error'
                              and (run_dir/'programs'/target.pair/'session.json').is_file())
            if entry['status'] != 'pending' and not continue_session:
                continue
            remaining = max_calls - state['model_calls']
            if remaining <= 0:
                break
            pending = sum(state['programs'][t.pair]['status'] in ('pending','execution_error') for t in targets[index:])
            # Не расходуем весь общий бюджет на первую сложную программу.
            turns = min(turns_per_program, max(1, remaining//pending))
            if continue_session:
                old=json.loads((run_dir/'programs'/target.pair/'session.json').read_text())
                turns=min(turns,max(0,turns_per_program-len(old['turns'])))
                if not turns:
                    entry['status']='turn_limit'
                    checkpoint()
                    continue
            entry.update(status='running', allocated_turns=turns)
            for key in ('error_type','cause_type','http_status','retry_after_seconds','api_error_code'):
                entry.pop(key,None)
            checkpoint()
            if progress:
                progress({'pair': target.pair, 'status': 'running', 'allocated_turns': turns})
            pair_dir = run_dir/'programs'/target.pair
            try:
                client = BudgetClient(client_factory(target), state, checkpoint, max_calls)
                tools_class = LocalTools if tools_factory is None else tools_factory
                tools = tools_class(target, pair_dir, timeout=timeout, validation_problem=adapter,
                                   max_input_bytes=max_input_bytes,skills_dir=skills_dir,
                                   shared_skills=shared_skills)
                result = run_session(client, tools, max_turns=turns, max_tokens=max_tokens,
                                     instructions=AUTONOMOUS_INSTRUCTIONS if instructions is None else instructions,
                                     auto_save=True,resume=continue_session)
                entry.update(result)
                if tools.saved:
                    entry['candidate'] = export_candidate(run_dir, pair_dir, target, source_hashes[target.pair])
            except Exception as error:
                # Текст исключения клиента может содержать секреты — не сохраняем.
                entry.update(status='execution_error', **safe_error(error))
                state['status'] = 'execution_error'
                checkpoint()
                if progress:
                    progress({'pair': target.pair, 'status': 'execution_error'})
                break
            checkpoint()
            if progress:
                progress({'pair': target.pair, 'status': entry['status']})
        if state['status'] != 'execution_error':
            statuses = [entry['status'] for entry in state['programs'].values()]
            state['status'] = ('complete' if all(s == 'saved_locally' for s in statuses)
                               else 'budget_exhausted' if 'pending' in statuses else 'partial')
        checkpoint()
        return state


def command(args):
    targets = discover_task(args.task_dir)
    if args.inspect:
        print(json.dumps({'task_dir': str(Path(args.task_dir).resolve()),
                          'programs': [t.pair for t in targets],
                          'adapter': contract_for(targets[0].statement),
                          'scope': 'local_only'}, ensure_ascii=False, indent=2))
        return 0
    api_record = None
    if args.replay_dir:
        replay_dir = Path(args.replay_dir).resolve()
        def client_factory(target):
            return ReplayClient(replay_dir/f'{target.pair}.json')
    else:
        from urllib.parse import urlsplit
        from api import ApiSettings, OpenAIChatClient
        settings = replace(ApiSettings.from_environment(ROOT), max_attempts=1)
        if urlsplit(settings.endpoint).path.rstrip('/') != '/v1/chat/completions':
            raise BaselineError('Разрешён только API модели /v1/chat/completions')
        api_record = settings.public_record()
        def client_factory(target):
            return OpenAIChatClient(settings)
    runs = HERE/'.runs'/'tasks'
    run_dir = Path(args.resume).resolve() if args.resume else runs/uuid.uuid4().hex
    if not run_dir.is_relative_to(runs.resolve()):
        raise BaselineError('Продолжать можно только локальный запуск из .runs/tasks/')
    run_dir.mkdir(parents=True, exist_ok=True)
    def progress(value):
        print(json.dumps(value, ensure_ascii=False), flush=True)
    state = run_task(args.task_dir, run_dir, client_factory,
                     max_calls=args.max_model_calls, turns_per_program=args.turns_per_program,
                     max_tokens=args.max_tokens, timeout=args.program_timeout,
                     resume=bool(args.resume), progress=progress, model_record=api_record)
    print(json.dumps({'run_dir': str(run_dir), **state}, ensure_ascii=False, indent=2))
    return 0 if state['status'] == 'complete' else 2
