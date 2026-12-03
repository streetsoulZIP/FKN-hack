"""Числовые семейства НОД и измерение CPU при ограниченном изменении записи."""
import hashlib
import json
import math
import random
import shutil
import time
import uuid

from core import BaselineError, file_sha256
from cpu_measure import measured_run
from local_agent import LocalTools
from local_validation import InvalidInput, validate

BOUND=10**9
LAYOUT_BOUND=128*1024*1024
CPU_LIMIT=2.0


def fuzz_cases(args):
    if (set(args)!={'limit','seed'} or type(args['limit']) is not int
            or not 1<=args['limit']<=128 or type(args['seed']) is not int):
        raise ValueError('Нужны limit: 1..128 и целый seed')
    rng=random.Random(args['seed']);cases=[]
    for index in range(args['limit']):
        scale=10**rng.randint(0,9)
        a=rng.randint(1,scale);b=rng.randint(1,scale)
        mode=index%6
        if mode==0:b=a
        elif mode==1:b=min(BOUND,a*rng.randint(1,16))
        elif mode==2:
            common=rng.randint(1,max(1,scale//16))
            a=common*rng.randint(1,min(16,BOUND//common))
            b=common*rng.randint(1,min(16,BOUND//common))
        elif mode==3:b=max(1,min(BOUND,a+rng.choice([-1,1])))
        elif mode==4:
            a,b=1,1
            while True:
                nxt=a+b
                if nxt>scale:break
                a,b=b,nxt
        if rng.randrange(2):a,b=b,a
        cases.append(f'{a}\n{b}\n')
    return cases


def write_layout(path,a,b,prefix_bytes):
    if (any(type(v) is not int or not 1<=v<=BOUND for v in [a,b])
            or type(prefix_bytes) is not int or not 0<=prefix_bytes<=LAYOUT_BOUND):
        raise ValueError('A,B: 1..10^9; prefix_bytes: 0..128 МиБ')
    with path.open('wb') as f:
        f.write(f'{a}\n'.encode())
        remaining=prefix_bytes;block=b' '*(1024*1024)
        while remaining:
            count=min(remaining,len(block));f.write(block[:count]);remaining-=count
        f.write(f'{b}\n'.encode())


def classify_cpu(reference,checked,expected):
    result={'reference':reference,'checked':checked,'independent_expected':expected,'confirmed':False}
    if (reference['status']!='ok' or reference['truncated_stdout'] or reference['truncated_stderr']
            or reference['stdout'].split()!=[expected] or reference['cpu_seconds']>CPU_LIMIT):
        return dict(result,status='reference_error')
    if checked['status']=='timeout':return dict(result,status='local_timeout')
    if checked['truncated_stdout'] or checked['truncated_stderr']:return dict(result,status='output_limit')
    if checked['status']=='runtime_error':return dict(result,status='runtime_error',confirmed=True)
    if checked['stdout'].split()!=[expected]:return dict(result,status='different',confirmed=True)
    if checked['cpu_seconds']>CPU_LIMIT:return dict(result,status='local_cpu_limit',confirmed=True)
    return dict(result,status='same')


class Tools(LocalTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if self.validation_problem!=2:raise BaselineError('Требуется контракт задачи 2')
        for path in (self.run_dir/'families').glob('*.json'):
            record=json.loads(path.read_text())
            if record['source_hashes']!=self.source_hashes:raise BaselineError('Изменились исходники семейства')
            for row in record['checks']:
                if 'reference' in row['result']:
                    self.checked_inputs[hashlib.sha256(row['input'].encode()).hexdigest()]=row['result']

    def tool_specs(self):
        base=super().tool_specs();specs={n:base[n] for n in ['select_skills','run_pair','run_batch','save_candidate','finish']}
        specs['run_gcd_fuzz']={'args':{'limit':'Число входов: 1..128.','seed':'Целый seed.'},
            'description':'Общий случайный поиск по разным масштабам и отношениям операндов; без готовых контртестов.'}
        specs['run_gcd_layout']={'args':{'A':'Целое 1..10^9.','B':'Целое 1..10^9.',
            'prefix_bytes':'Число ASCII-пробелов перед B во второй строке: 0..134217728.'},
            'description':'Проверить ту же числовую пару при другой записи; измерить настоящий CPU обоих процессов с O2. Специальный файловый инструмент допускает до 128 МиБ пробелов вне обычного лимита JSON stdin. Успех по CPU требует трёх измерений; неизвестные ограничения платформы остаются непроверенными.'}
        return specs

    def check(self,data):
        result=super().check(data);a,b=map(int,data.split());expected=str(math.gcd(a,b))
        if result.get('reference',{}).get('status')=='ok' and result['reference']['stdout'].split()!=[expected]:
            return dict(result,status='independent_reference_error',confirmed=False,independent_expected=expected)
        return dict(result,independent_expected=expected)

    def call(self,name,args):
        if name=='select_skills':
            already=set(self.loaded);result=super().call(name,args)
            extras=[n for n in ['task-strategy','gcd-coverage'] if n in self.catalog and n not in self.loaded]
            if extras:result['skills'].update(super().call(name,{'names':extras,'reason':'Методы профиля НОД.'})['skills'])
            result['skills']={n:s for n,s in result['skills'].items() if n not in already}
            return result
        if name not in ('run_gcd_fuzz','run_gcd_layout'):return super().call(name,args)
        self.validate_tool_call(name,args)
        if not self.selected:raise ValueError('Сначала select_skills')
        if name=='run_gcd_layout':return self.layout(args)
        cases=fuzz_cases(args);directory=self.run_dir/'families';directory.mkdir(exist_ok=True)
        artifact=directory/f'{uuid.uuid4().hex}.json'
        record={'tool':name,'parameters':args,'source_hashes':self.source_hashes,'checks':[]}
        status='family_completed';found=None;started=time.monotonic()
        try:
            for value in cases:
                if time.monotonic()-started>12:status='family_time_budget';break
                check=self.call('run_pair',{'input':value});record['checks'].append({'input':value,'result':check})
                artifact.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
                if check.get('confirmed'):found=value;status='family_confirmed';break
        except BaseException:
            status='family_execution_error';raise
        finally:
            record['status']=status;artifact.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        result={'status':status,'confirmed':found is not None,'considered':len(record['checks']),
                'tested':sum(row['result']['status']!='duplicate_candidate' for row in record['checks']),
                'artifact':str(artifact),'sample':record['checks'][-3:]}
        if found is not None:result['input']=found
        return result

    def layout(self,args):
        # Числа проверяются обычным валидатором. Пробелы генерируются ограниченно
        # и потоково; это явно отдельный контракт, не обход JSON-лимита.
        a,b,prefix=args['A'],args['B'],args['prefix_bytes']
        directory=self.run_dir/'layouts';directory.mkdir(exist_ok=True)
        path=directory/f'{uuid.uuid4().hex}.in'
        write_layout(path,a,b,prefix);validate(2,f'{a}\n{b}\n'.encode())
        commands=[self.runner.prepare(source) for source in [self.target.reference,self.target.wrong]]
        expected=str(math.gcd(a,b));checks=[]
        record={'scope':'local_only','parameters':args,'source_hashes':self.source_hashes,
                'input_sha256':file_sha256(path),'input_bytes':path.stat().st_size,'checks':checks,
                'limits':{'cpu_seconds':CPU_LIMIT,'wall_timeout':10,'max_prefix_bytes':LAYOUT_BOUND},
                'platform_layout_constraints_verified':False}
        journal=path.with_suffix('.json')
        try:
            for _ in range(3):
                ref=measured_run(commands[0],path);other=measured_run(commands[1],path)
                checks.append(classify_cpu(ref,other,expected))
                journal.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
                if not checks[-1]['confirmed']:break
            stable=(len(checks)==3 and all(c['confirmed'] and c['status']==checks[0]['status']
                    and c['reference']['stdout']==checks[0]['reference']['stdout']
                    and c['checked']['stdout']==checks[0]['checked']['stdout']
                    and c['checked']['returncode']==checks[0]['checked']['returncode'] for c in checks))
            if not stable:return {'status':'layout_not_confirmed','checks':checks,'artifact':str(journal)}
            candidate=self.run_dir/f'{self.target.pair}.in';shutil.copyfile(path,candidate)
            evidence={'pair':self.target.pair,'scope':'local_only','source_hashes':self.source_hashes,
                      'input_sha256':record['input_sha256'],'checks':checks[1:],'skills':sorted(self.loaded),
                      'layout_parameters':args,'cpu_probe_artifact':str(journal),
                      'platform_layout_constraints_verified':False}
            (self.run_dir/'evidence.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
            self.saved=candidate
            return {'status':'saved_locally','path':str(candidate),'evidence':evidence}
        finally:
            # Неуспешный вход восстанавливается из parameters + hash; не держим
            # несколько больших файлов. Успешный скопирован в candidate.
            path.unlink()
