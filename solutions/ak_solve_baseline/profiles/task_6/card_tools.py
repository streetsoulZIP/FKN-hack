"""Выбранные Qwen сетки и общий случайный поиск, без готовых контртестов и кода модели."""
import hashlib
import json
import math
from pathlib import Path
import random
import time
import uuid

from core import BaselineError
from local_agent import LocalTools
from local_validation import InvalidInput, validate


def integers(values, name, low, high, max_length=64):
    if (not isinstance(values,list) or not 1 <= len(values) <= max_length
            or any(type(v) is not int or not low <= v <= high for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f'{name}: нужен непустой список разных целых {low}..{high}')
    return values


def domain_values(value,name,low,high,max_list=64,max_range=None):
    if isinstance(value,dict) and set(value)=={'min','max'}:
        a,b=value['min'],value['max']
        if (type(a) is not int or type(b) is not int or not low <= a <= b <= high
                or (max_range is not None and b-a+1 > max_range)):
            raise ValueError(f'{name}: некорректный диапазон min/max')
        return range(a,b+1)
    return integers(value,name,low,high,max_list)


def family_cases(args):
    """Равномерное покрытие декартова произведения без развёртывания всего набора."""
    if set(args) != {'seconds','durations','tail','limit','seed'}:
        raise ValueError('Нужны seconds, durations, tail, limit, seed')
    domains=args['durations']
    if not isinstance(domains,list) or not 1 <= len(domains) <= 31:
        raise ValueError('durations: от 1 до 31 домена длительностей по порядку номиналов')
    domains=[domain_values(domain,f'durations[{i}]',1,10**9) for i,domain in enumerate(domains)]
    tail=args['tail'];limit=args['limit'];seed=args['seed']
    if type(tail) is not int or not 1 <= tail <= 10**9:
        raise ValueError('tail должен быть целым 1..10^9')
    if type(limit) is not int or not 1 <= limit <= 128 or type(seed) is not int:
        raise ValueError('limit: 1..128, seed: целое число')
    seconds=args['seconds']
    fixed_seconds=None
    if isinstance(seconds,list) or (isinstance(seconds,dict) and set(seconds)=={'min','max'}):
        fixed_seconds=domain_values(seconds,'seconds',1,10**9)
        specification_count=len(fixed_seconds)
    elif isinstance(seconds,dict) and set(seconds)=={'card','multipliers','offsets'}:
        card=seconds['card']
        if type(card) is not int or not 0 <= card <= 30:
            raise ValueError('seconds.card: индекс 0..30')
        multipliers=domain_values(seconds['multipliers'],'multipliers',1,10**9,16,16)
        offsets=domain_values(seconds['offsets'],'offsets',-10**9,10**9,16,16)
        specification_count=len(multipliers)*len(offsets)
    else:
        raise ValueError('seconds: список M или объект card/multipliers/offsets')
    sizes=[len(d) for d in domains]+[specification_count]
    total=math.prod(sizes)
    count=min(total,limit)
    rng=random.Random(seed)
    cases=[]
    for sample in range(count):
        index=rng.randrange(sample*total//count,(sample+1)*total//count)
        coordinates=[];remaining=index
        for size in reversed(sizes):
            coordinates.append(remaining%size);remaining//=size
        coordinates.reverse()
        durations=[domain[c] for domain,c in zip(domains,coordinates)]+[tail]*(31-len(domains))
        spec_index=coordinates[-1]
        if fixed_seconds is not None:
            need=fixed_seconds[spec_index]
        else:
            multiplier=multipliers[spec_index//len(offsets)]
            offset=offsets[spec_index%len(offsets)]
            need=durations[seconds['card']]*multiplier+offset
        text=f'{need}\n'+ ' '.join(map(str,durations))+'\n'
        cases.append(text)
    return total,cases


def independent_cost(data):
    """Целочисленный oracle через максимальное покрытие фиксированного бюджета."""
    validate(6,data)
    need,*durations=map(int,data.split())
    best=[durations[0]]
    for value in durations[1:]:
        best.append(max(value,2*best[-1]))
    lo,hi=0,need
    while lo < hi:
        budget=(lo+hi)//2
        coverage=sum(value for i,value in enumerate(best) if budget>>i&1)
        if coverage >= need:
            hi=budget
        else:
            lo=budget+1
    return lo


def fuzz_cases(args):
    """Общие случайные семейства по ограничениям, без таблицы известных входов."""
    if (set(args)!={'limit','seed'} or type(args['limit']) is not int
            or not 1 <= args['limit'] <= 128 or type(args['seed']) is not int):
        raise ValueError('Нужны limit: 1..128 и целый seed')
    rng=random.Random(args['seed']);cases=[]
    bound=10**9
    for sample in range(args['limit']):
        scale=10**rng.randint(1,9)
        active=rng.randint(3,31)
        base=rng.randint(1,max(1,scale//(1<<min(active,30))))
        durations=[]
        for i in range(active):
            if sample%3==0:
                value=rng.randint(1,scale)
            elif sample%3==1:
                value=rng.randint(1,min(bound,base*(1<<i)))
            else:
                value=max(1,min(bound,base*(1<<i)+rng.randint(-base,base)))
            durations.append(value)
        durations += [1]*(31-active)
        if sample%4==0:
            need=rng.randint(1,scale)
        else:
            value=rng.choice(durations[:active])
            multiple=rng.randint(1,min(16,bound//value))
            offset=(0,-1,1)[sample%3]
            need=max(1,min(bound,value*multiple+offset))
        cases.append(f'{need}\n'+' '.join(map(str,durations))+'\n')
    return cases


class Tools(LocalTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if self.validation_problem != 6:
            raise BaselineError('Инструменты карточек требуют проверенного контракта задачи 6')
        self._inside_grid=False
        self._family_attempted=False
        for path in (self.run_dir/'families').glob('*.json'):
            record=json.loads(path.read_text())
            if record.get('source_hashes') != self.source_hashes:
                raise BaselineError('История семейств не соответствует исходникам')
            self._family_attempted=True
            for row in record.get('checks',[]):
                if 'reference' in row.get('result',{}):
                    digest=hashlib.sha256(row['input'].encode()).hexdigest()
                    self.checked_inputs[digest]=row['result']

    def tool_specs(self):
        base=super().tool_specs()
        specs={name:base[name] for name in ['select_skills','run_pair','save_candidate','finish']}
        selection=specs['select_skills']
        specs['select_skills']=dict(selection,args=dict(selection['args'],
            reason='Одно короткое предложение, до 160 символов, почему нужны эти скиллы. Без анализа исходников.'))
        specs['run_card_grid']={
            'args':{
                'seconds':'M: список, {min,max} или {card,multipliers,offsets}.',
                'durations':'Домены a0,a1,...: списки или {min,max}, до 31 позиции.',
                'tail':'Длительность остальных позиций, 1..10^9.',
                'limit':'Число проверок, 1..128.',
                'seed':'Целый seed, выбранный моделью.'},
            'description':'Основная проверка семейства настоящими программами и целочисленным oracle; остановка на первом расхождении. Параметры и формат описаны в card-coverage.'}
        specs['run_card_fuzz']={
            'args':{'limit':'Число проверок, 1..128.','seed':'Целый seed, выбранный моделью.'},
            'description':'Широкий воспроизводимый поиск: случайные масштабы по ограничениям задачи, независимые длительности, близкая выгодность номиналов и границы потребности. Готовых входов нет; реальные программы и oracle проверяют каждый результат.'}
        return specs

    def check(self,data):
        result=super().check(data)
        expected=str(independent_cost(data))
        reference=result.get('reference',{})
        if reference.get('status')=='ok' and reference.get('stdout','').split()!=[expected]:
            return dict(result,status='independent_reference_error',confirmed=False,
                        independent_expected=expected)
        return dict(result,independent_expected=expected)

    def call(self,name,args):
        if name=='read_task':
            if args!={} or self.target.source_hashes()!=self.source_hashes:
                raise ValueError('Некорректный повторный запрос материалов')
            return {'status':'materials_already_in_context',
                    'detail':'Полное условие, эталон и проверяемый исходник уже переданы в первом сообщении с материалами. Повтор не добавляет данных.'}
        if name=='validate_input':
            return self.call('run_pair',args)
        if name=='select_skills':
            already=set(self.loaded)
            result=super().call(name,args)
            extra=[n for n in ['task-strategy','card-coverage','card-arithmetic']
                   if n in self.catalog and n not in self.loaded]
            if extra:
                bundled=super().call(name,{'names':extra,'reason':'Обязательный пакет скиллов профиля карточек.'})
                result['skills'].update(bundled['skills'])
            result['profile_skills']=extra
            result['already_loaded']=sorted(n for n in result['skills'] if n in already)
            result['skills']={n:text for n,text in result['skills'].items() if n not in already}
            return result
        if name in ('run_pair','validate_input') and not self._inside_grid and not self._family_attempted:
            self.validate_tool_call(name,args)
            if not self.selected:
                raise ValueError('Сначала select_skills')
            return {'status':'card_family_required','detail':'Этот профиль начинает проверку через run_card_fuzz или run_card_grid. Выберите seed и бюджет либо параметры сетки самостоятельно; после первого семейства доступны и отдельные stdin.'}
        if name not in ('run_card_grid','run_card_fuzz'):
            return super().call(name,args)
        self.validate_tool_call(name,args)
        if not self.selected:
            raise ValueError('Сначала select_skills')
        if name=='run_card_fuzz':
            cases=fuzz_cases(args);total=len(cases)
        else:
            total,cases=family_cases(args)
        self._family_attempted=True
        directory=self.run_dir/'families';directory.mkdir(exist_ok=True)
        artifact=directory/f'{uuid.uuid4().hex}.json'
        record={'scope':'local_only','tool':name,'parameters':args,'source_hashes':self.source_hashes,
                'total_combinations':total,'checks':[]}

        def flush():
            temporary=artifact.with_suffix('.tmp')
            temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
            temporary.replace(artifact)

        started=time.monotonic();sample=[];status='card_grid_completed'
        found=None
        self._inside_grid=True
        try:
            for value in cases:
                if time.monotonic()-started > 12:
                    status='card_grid_time_budget';break
                try:
                    check=self.call('run_pair',{'input':value})
                except (InvalidInput,ValueError) as error:
                    check={'status':'invalid_input','error':str(error)}
                record['checks'].append({'input':value,'result':check})
                numbers=list(map(int,value.split()))
                sample.append({'seconds':numbers[0],'durations_prefix':numbers[1:1+len(args.get('durations',numbers[1:]))],
                               'tail':args.get('tail'),'status':check['status'],
                               'reference_stdout':check.get('reference',{}).get('stdout'),
                               'checked_stdout':check.get('checked',{}).get('stdout')})
                flush()
                if check.get('confirmed'):
                    status='card_grid_confirmed';found=value;break
        except BaseException:
            status='card_grid_execution_error'
            raise
        finally:
            self._inside_grid=False
            record['status']=status;flush()
        executed=sum(c['result']['status'] not in ('invalid_input','duplicate_candidate')
                     for c in record['checks'])
        output={'status':status,'confirmed':found is not None,'tested':executed,
                'considered':len(record['checks']),
                'total_combinations':total,'artifact':str(artifact),'sample':sample[-4:]}
        if found is not None:
            output['input']=found
        return output
