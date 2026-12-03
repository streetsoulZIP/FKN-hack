"""Самостоятельный бейслайн AK_solve без отправки результатов."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE/'engine'))
import harness
from core import BaselineError, file_sha256
from task_agent import task_lock, write_json


def summarize(run_dir,state):
    programs={}
    for pair,entry in state['programs'].items():
        row={'status':entry['status']}
        if entry['status']=='saved_locally':
            candidate=run_dir/'candidates'/f'{pair}.in'
            evidence_path=candidate.with_suffix('.json')
            evidence=json.loads(evidence_path.read_text())
            checks=evidence.get('checks',[])
            if (evidence.get('pair')!=pair or len(checks)!=2 or not all(c.get('confirmed') for c in checks)
                    or file_sha256(candidate)!=evidence['input_sha256']):
                raise BaselineError('Не прошла проверка целостности результата')
            row.update(candidate=str(candidate),evidence=str(evidence_path),kind=checks[0]['status'])
            if evidence.get('platform_layout_constraints_verified') is False:
                row['platform_layout_constraints_verified']=False
        programs[pair]=row
    return {'run_id':run_dir.name,'run_dir':str(run_dir),'status':state['status'],
            'model_calls':state['model_calls'],'programs':programs}


def main(argv=None,*,base_dir=HERE):
    base=Path(base_dir).resolve()
    parser=argparse.ArgumentParser(description='Бейслайн AK_solve: автономный Qwen, локальная проверка, resume')
    selection=parser.add_mutually_exclusive_group()
    selection.add_argument('--task',type=int,nargs='+',choices=range(1,11),help='Одна или несколько задач')
    selection.add_argument('--all',action='store_true',help='Все десять профилей последовательно')
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect',action='store_true',help='Проверить настройки без API и исполнения программ')
    mode.add_argument('--model-api',action='store_true',help='Запустить автономный Qwen через API модели')
    mode.add_argument('--replay-dir',help='Локально исполнить ответы <задача>-<программа>.json без API')
    parser.add_argument('--resume',help='ID общего запуска из собственного .runs/')
    parser.add_argument('--max-model-calls',type=int,help='Бюджет на одну задачу, 1..300; сохраняется при resume')
    args=parser.parse_args(argv)
    if args.resume and (args.task or args.all):parser.error('--resume уже задаёт сохранённый список задач')
    if not args.resume and not (args.task or args.all):parser.error('Укажите --task, --all или --resume')
    if args.task and len(set(args.task))!=len(args.task):parser.error('Номера задач не должны повторяться')
    if args.max_model_calls is not None and not 1<=args.max_model_calls<=300:parser.error('Бюджет: 1..300 на задачу')
    batch=None;batch_dir=None
    try:
        manifest=json.loads((base/'manifest.json').read_text())
        if manifest.get('schema_version')!=1:raise BaselineError('Неизвестная версия профиля AK_solve')
        available=sorted(int(n) for n in manifest['profiles'])
        runs=base/'.runs'
        if args.resume:
            batch_dir=(runs/args.resume).resolve()
            if batch_dir.parent!=runs.resolve():raise BaselineError('Продолжение разрешено только из собственного .runs/')
            batch=json.loads((batch_dir/'batch.json').read_text())
            tasks=batch['tasks']
        else:tasks=available if args.all else args.task
        if any(n not in available or not 1<=n<=10 for n in tasks):raise BaselineError('Нет выбранного профиля AK_solve')
        if args.inspect:
            for task in tasks:
                profile_args=['--inspect']
                entry={} if batch is None else batch['profiles'][str(task)]
                if entry.get('run_id'):profile_args+=['--resume',entry['run_id']]
                if harness.main(base/'profiles'/f'task_{task}',profile_args):return 1
            return 0
        run_mode='model-api' if args.model_api else 'replay'
        replay_dir=str(Path(args.replay_dir).resolve()) if args.replay_dir else None
        if batch is not None:
            if batch['mode']!=run_mode or batch.get('replay_dir')!=replay_dir:
                raise BaselineError('Продолжение требует того же режима и источника ответов')
        else:
            batch_dir=runs/uuid.uuid4().hex;batch_dir.mkdir(parents=True)
            batch={'schema_version':1,'scope':'local_only','submission_enabled':False,
                   'started_at':datetime.now(timezone.utc).isoformat(),'mode':run_mode,
                   'replay_dir':replay_dir,'tasks':tasks,'status':'pending',
                   'max_model_calls':args.max_model_calls,
                   'profiles':{str(n):{'status':'pending'} for n in tasks}}
        if args.max_model_calls is not None:batch['max_model_calls']=args.max_model_calls
        def checkpoint():write_json(batch_dir/'batch.json',batch)
        # Одна активная сессия: без незаметного параллельного расхода квоты.
        with task_lock(runs):
            batch['status']='running';checkpoint()
            print(json.dumps({'batch_id':batch_dir.name,'batch_dir':str(batch_dir),'scope':'local_only'},ensure_ascii=False),flush=True)
            for task in tasks:
                entry=batch['profiles'][str(task)]
                if entry['status'] in ('complete','partial'):continue
                profile=base/'profiles'/f'task_{task}'
                profile_args=['--model-api'] if args.model_api else ['--replay-dir',replay_dir]
                if entry.get('run_id'):
                    # Без task.json запросов модели ещё не было: бюджет сохраняется
                    # до HTTP. Незавершённую подготовку можно начать заново.
                    if (profile/'.runs'/entry['run_id']/'task.json').is_file():
                        profile_args+=['--resume',entry['run_id']]
                if batch.get('max_model_calls') is not None:profile_args+=['--max-model-calls',str(batch['max_model_calls'])]
                def on_run(run_dir):
                    entry.update(status='running',run_id=run_dir.name,run_dir=str(run_dir));checkpoint()
                def on_result(run_dir,state):
                    entry.update(summarize(run_dir,state));checkpoint()
                code=harness.main(profile,profile_args,on_run=on_run,on_result=on_result)
                if code==1 or entry['status'] in ('running','execution_error'):
                    batch['status']='execution_error'
                    if code==1:entry['status']='execution_error'
                    checkpoint();return 2 if code!=1 else 1
            batch['status']='complete' if all(e['status']=='complete' for e in batch['profiles'].values()) else 'partial'
            batch['model_calls']=sum(e.get('model_calls',0) for e in batch['profiles'].values())
            batch['locally_confirmed_pairs']=sum(p['status']=='saved_locally' for e in batch['profiles'].values() for p in e.get('programs',{}).values())
            checkpoint()
            print(json.dumps({'batch_id':batch_dir.name,'status':batch['status'],'locally_confirmed_pairs':batch['locally_confirmed_pairs'],
                              'scope':'local_only','results':str(batch_dir/'batch.json')},ensure_ascii=False,indent=2))
            return 0 if batch['status']=='complete' else 2
    except KeyboardInterrupt:
        if batch is not None and batch_dir is not None:
            batch['status']='interrupted';write_json(batch_dir/'batch.json',batch)
        print('Запуск прерван; сохранённые идентификаторы остаются для проверки и продолжения.',file=sys.stderr)
        return 130
    except (BaselineError,ValueError,OSError,KeyError) as error:
        # Не переносим потенциальный текст API-исключений в общий журнал.
        print(f'Ошибка бейслайна AK_solve: {type(error).__name__}',file=sys.stderr)
        return 1


if __name__=='__main__':raise SystemExit(main())
