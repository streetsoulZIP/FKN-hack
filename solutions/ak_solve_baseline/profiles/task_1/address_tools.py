"""Общие семейства адресных наблюдений без готовых контртестов."""
import hashlib
import json
import math
import random
import time
import uuid

from core import BaselineError
from local_agent import LocalTools
from local_validation import InvalidInput, validate

BOUND=10**6


def independent_address(data):
    """Интервал числа квартир на этаже; обход участков постоянного частного."""
    validate(1,data)
    k,m,k2,p2,n2=map(int,data.split())
    if n2>m:
        return '-1 -1'
    floor=(p2-1)*m+n2
    lo=(k2+floor-1)//floor
    hi=(k2-1)//(floor-1) if floor>1 else max(k,k2)
    if lo>hi:
        return '-1 -1'
    entrances=set();floors=set();x=lo
    while x<=hi:
        quotient=(k-1)//x
        entrances.add(quotient//m+1);floors.add(quotient%m+1)
        if len(entrances)>1 and len(floors)>1:
            return '0 0'
        x=min(hi,(k-1)//quotient)+1 if quotient else hi+1
    return f'{next(iter(entrances)) if len(entrances)==1 else 0} {next(iter(floors)) if len(floors)==1 else 0}'


def budget(args,fields):
    if (set(args)!=fields or type(args.get('limit')) is not int
            or not 1<=args['limit']<=128 or type(args.get('seed')) is not int):
        raise ValueError('Нужны описанные поля, limit: 1..128 и целый seed')


def fuzz_cases(args):
    budget(args,{'limit','seed'})
    rng=random.Random(args['seed']);cases=[]
    for index in range(args['limit']):
        scale=10**rng.randint(0,6)
        m=rng.randint(1,scale);q=rng.randint(1,scale)
        k2=rng.randint(1,scale)
        global_floor=(k2-1)//q
        p2=global_floor//m+1;n2=global_floor%m+1
        k=rng.randint(1,scale)
        mode=index%4
        if mode==0:
            p2=rng.randint(1,scale);n2=rng.randint(1,scale)
        elif mode==2:
            # Нарушение одного поля наблюдения, включая несуществующий этаж.
            if rng.randrange(2):
                n2=min(BOUND,n2+rng.choice([-1,1,m]))
                n2=max(1,n2)
            else:
                p2=max(1,min(BOUND,p2+rng.choice([-1,1])))
        elif mode==3:
            # Границы квартир на этаже и в подъезде.
            k=max(1,min(BOUND,rng.choice([q,q*m,k2])+rng.choice([-1,0,1])))
        if index%5==0:
            k=k2
        cases.append(f'{k} {m} {k2} {p2} {n2}\n')
    return len(cases),cases


def grid_cases(args):
    names=['K1','M','K2','P2','N2']
    budget(args,{'domains','limit','seed'})
    if not isinstance(args['domains'],dict) or set(args['domains'])!=set(names):
        raise ValueError('domains: ровно K1, M, K2, P2, N2')
    domains=[]
    for name in names:
        value=args['domains'][name]
        if isinstance(value,dict) and set(value)=={'min','max'}:
            a,b=value['min'],value['max']
            if type(a) is not int or type(b) is not int or not 1<=a<=b<=BOUND:
                raise ValueError('Диапазон должен лежать в 1..10^6')
            domains.append(range(a,b+1))
        elif (isinstance(value,list) and 1<=len(value)<=64
              and all(type(v) is int and 1<=v<=BOUND for v in value)
              and len(set(value))==len(value)):
            domains.append(value)
        else:
            raise ValueError('Домен: список разных целых или {min,max}')
    total=math.prod(map(len,domains));count=min(total,args['limit'])
    rng=random.Random(args['seed']);cases=[]
    for i in range(count):
        coordinate=rng.randrange(i*total//count,(i+1)*total//count);values=[]
        for domain in reversed(domains):
            values.append(domain[coordinate%len(domain)]);coordinate//=len(domain)
        cases.append(' '.join(map(str,reversed(values)))+'\n')
    return total,cases


class Tools(LocalTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if self.validation_problem!=1:
            raise BaselineError('Инструменты адресов требуют проверенного контракта задачи 1')
        for path in (self.run_dir/'families').glob('*.json'):
            record=json.loads(path.read_text())
            if record['source_hashes']!=self.source_hashes:
                raise BaselineError('История семейств не соответствует исходникам')
            for row in record['checks']:
                if 'reference' in row['result']:
                    self.checked_inputs[hashlib.sha256(row['input'].encode()).hexdigest()]=row['result']

    def tool_specs(self):
        base=super().tool_specs()
        specs={n:base[n] for n in ['select_skills','run_pair','save_candidate','finish']}
        specs['run_address_fuzz']={'args':{'limit':'Число входов: 1..128.','seed':'Целый seed.'},
            'description':'Общий случайный поиск по ограничениям: согласованные, независимые и изменённые наблюдения, границы квартир. Без готовых входов.'}
        specs['run_address_grid']={'args':{'domains':'Объект K1,M,K2,P2,N2: каждый домен — список или {min,max}.','limit':'Число точек: 1..128.','seed':'Целый seed.'},
            'description':'Проверить самостоятельно выбранную сетку пяти входных величин; большая сетка воспроизводимо выбирается по всему произведению.'}
        return specs

    def check(self,data):
        result=super().check(data);expected=independent_address(data)
        if result.get('reference',{}).get('status')=='ok' and result['reference']['stdout'].split()!=expected.split():
            return dict(result,status='independent_reference_error',confirmed=False,independent_expected=expected)
        return dict(result,independent_expected=expected)

    def call(self,name,args):
        if name=='select_skills':
            already=set(self.loaded);result=super().call(name,args)
            if 'task-strategy' in self.catalog and 'task-strategy' not in self.loaded:
                bundled=super().call(name,{'names':['task-strategy'],'reason':'Профильный метод поиска адресов.'})
                result['skills'].update(bundled['skills'])
            result['skills']={n:text for n,text in result['skills'].items() if n not in already}
            return result
        if name not in ('run_address_fuzz','run_address_grid'):
            return super().call(name,args)
        self.validate_tool_call(name,args)
        if not self.selected:
            raise ValueError('Сначала select_skills')
        total,cases=fuzz_cases(args) if name=='run_address_fuzz' else grid_cases(args)
        directory=self.run_dir/'families';directory.mkdir(exist_ok=True)
        artifact=directory/f'{uuid.uuid4().hex}.json'
        record={'scope':'local_only','tool':name,'parameters':args,'source_hashes':self.source_hashes,'total_combinations':total,'checks':[]}
        started=time.monotonic();found=None;status='family_completed'
        try:
            for value in cases:
                if time.monotonic()-started>12:
                    status='family_time_budget';break
                try:check=self.call('run_pair',{'input':value})
                except (InvalidInput,ValueError) as error:check={'status':'invalid_input','error':str(error)}
                record['checks'].append({'input':value,'result':check})
                artifact.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
                if check.get('confirmed'):
                    found=value;status='family_confirmed';break
        except BaseException:
            status='family_execution_error'
            raise
        finally:
            record['status']=status
            artifact.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
        sample=[{'input':row['input'],'status':row['result']['status'],
                 'reference_stdout':row['result'].get('reference',{}).get('stdout'),
                 'checked_stdout':row['result'].get('checked',{}).get('stdout')} for row in record['checks'][-4:]]
        result={'status':status,'confirmed':found is not None,'considered':len(record['checks']),
                'tested':sum(row['result']['status'] not in ('invalid_input','duplicate_candidate') for row in record['checks']),
                'total_combinations':total,'artifact':str(artifact),'sample':sample}
        if found is not None:result['input']=found
        return result
