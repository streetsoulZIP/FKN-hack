"""Общие малые семейства файлового менеджера с семантическим checker."""
import hashlib
import json
import math
import random
import shutil
import string
import time
import uuid

from core import BaselineError, file_sha256
from cpu_measure import measured_run
from file_manager_check import parse_input, valid_output
from local_agent import LocalTools


def budget(args,fields):
    if (set(args)!=fields or type(args.get('limit')) is not int
            or not 1<=args['limit']<=128 or type(args.get('seed')) is not int):
        raise ValueError('Нужны описанные поля, limit: 1..128, seed: целое')


def render(names,targets):
    value=str(len(names))+'\n'+'\n'.join(names)+'\n'+str(len(targets))+'\n'+' '.join(map(str,targets))+'\n'
    parse_input(value.encode())
    return value


def fuzz_cases(args):
    budget(args,{'limit','seed'});rng=random.Random(args['seed']);cases=[]
    for index in range(args['limit']):
        n=rng.randint(1,4) if index%5==0 else rng.randint(5,40)
        alphabet=''.join(rng.sample(string.ascii_lowercase,rng.randint(2,5)))
        root=''.join(rng.choice(alphabet) for _ in range(rng.randint(1,4)))
        names=[];seen=set()
        for i in range(n):
            if index%4==0:
                word=''.join(rng.choice(alphabet) for _ in range(rng.randint(1,8)))
            elif index%4==1:
                word=root if i==0 else root+''.join(rng.choice(alphabet) for _ in range(rng.randint(1,8)))
            elif index%4==2:
                word=root+alphabet[i%len(alphabet)]*(i//len(alphabet))
            else:
                word=rng.choice(alphabet)+root[:rng.randint(1,len(root))]+rng.choice(alphabet)
            while word in seen:
                word+=rng.choice(alphabet)
            seen.add(word);names.append(word)
        rng.shuffle(names)
        targets=[rng.randint(1,n) for _ in range(rng.randint(1,10))]
        if len(targets)>1 and index%3==0:targets[1]=targets[0]
        cases.append(render(names,targets))
    return cases


def permutation_cases(args):
    budget(args,{'names','targets','limit','seed'})
    names=args['names'];targets=args['targets']
    if (not isinstance(names,list) or not 1<=len(names)<=40
            or any(not isinstance(s,str) or not 1<=len(s)<=200 for s in names)
            or not isinstance(targets,list) or not 1<=len(targets)<=10
            or any(type(t) is not int or not 1<=t<=len(names) for t in targets)):
        raise ValueError('Нужны до 40 имён длиной до 200 и до 10 номеров целей')
    render(names,targets)
    rng=random.Random(args['seed']);orders={tuple(names)};ordered=[tuple(names)]
    count=min(args['limit'],math.factorial(len(names)))
    for _ in range(count*30):
        if len(ordered)>=count:break
        copy=list(names);rng.shuffle(copy);key=tuple(copy)
        if key not in orders:orders.add(key);ordered.append(key)
    return [render(order,targets) for order in ordered]


def scale_input(args):
    if set(args)!={'files','length','common_prefix','queries','seed'}:
        raise ValueError('Нужны files,length,common_prefix,queries,seed')
    n,length,common,k,seed=[args[name] for name in ['files','length','common_prefix','queries','seed']]
    if (any(type(v) is not int for v in [n,length,common,k,seed]) or not 1<=n<=1000
            or not 1<=length<=2000 or not 0<=common<length or not 1<=k<=10):
        raise ValueError('files:1..1000, length:1..2000, common_prefix:0..length-1, queries:1..10, seed:целое')
    width=length-common
    if 26**min(width,3)<n:raise ValueError('Недостаточно различных суффиксов для числа файлов')
    rng=random.Random(seed);alphabet=list(string.ascii_lowercase);rng.shuffle(alphabet)
    prefix=''.join(rng.choice(alphabet) for _ in range(common));names=[]
    for index in range(n):
        value=index;letters=[]
        for _ in range(width):letters.append(alphabet[value%26]);value//=26
        names.append(prefix+''.join(letters))
    rng.shuffle(names)
    return render(names,[1]*k)


def hash_family(args):
    fields={'base','modulus','word_length','suffix','files','limit','seed'}
    budget(args,fields)
    base,mod,length,n=args['base'],args['modulus'],args['word_length'],args['files'];suffix=args['suffix']
    if (any(type(v) is not int for v in [base,mod,length,n]) or not 1<=base<=10**9
            or not 2<=mod<=2**63-1 or not 1<=length<=12 or not 2<=n<=40
            or not isinstance(suffix,str) or len(suffix)>16
            or any(c not in string.ascii_lowercase for c in suffix)):
        raise ValueError('Некорректные параметры хеша, длины, суффикса или числа файлов')
    rng=random.Random(args['seed']);seen={};collision=None
    for _ in range(50000):
        word=''.join(rng.choice(string.ascii_lowercase) for _ in range(length));value=0
        for c in word:value=(value*base+ord(c))%mod
        if value in seen and seen[value]!=word:collision=(seen[value],word,value);break
        seen[value]=word
    if collision is None:return [],None
    first,second,value=collision;cases=[]
    for _ in range(args['limit']):
        names=[first+suffix,second+suffix];unique=set(names)
        while len(names)<n:
            word=''.join(rng.choice(string.ascii_lowercase) for _ in range(rng.randint(1,8)))
            if word not in unique:unique.add(word);names.append(word)
        rng.shuffle(names)
        cases.append(render(names,[names.index(first+suffix)+1,names.index(second+suffix)+1]))
    return cases,{'first':first,'second':second,'hash':value,'samples_cap':50000}


class Tools(LocalTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        if self.validation_problem!=3:raise BaselineError('Требуется контракт файлового менеджера')
        self._negative_fuzz=0
        for path in (self.run_dir/'families').glob('*.json'):
            record=json.loads(path.read_text())
            if record['source_hashes']!=self.source_hashes:raise BaselineError('История не соответствует исходникам')
            if (record['tool']=='run_file_fuzz' and record.get('status') in ('family_completed','family_time_budget')
                    and any(row['result']['status']=='same' for row in record['checks'])):
                self._negative_fuzz+=1
            for row in record['checks']:
                if 'reference' in row['result']:
                    self.checked_inputs[hashlib.sha256(row['input'].encode()).hexdigest()]=row['result']

    def tool_specs(self):
        base=super().tool_specs();specs={n:base[n] for n in ['select_skills','run_pair','run_batch','save_candidate','finish']}
        specs['run_file_fuzz']={'args':{'limit':'Число входов: 1..128.','seed':'Целый seed.'},
            'description':'Общий воспроизводимый поиск малых списков файлов: разная длина, общие префиксы, порядок и повторные запросы. Все имена уникальны; семантический checker проверяет минимальность и достижение цели.'}
        specs['run_file_permutations']={'args':{'names':'Список разных lowercase-имён, до 40, длина до 200.',
            'targets':'До 10 номеров целей в 1..N, одинаковых для каждой перестановки.',
            'limit':'Число перестановок, 1..128.','seed':'Целый seed.'},
            'description':'Проверить разные порядки выбранных моделью имён с заданными номерами целей. Первая проверка — исходный порядок. Другая корректная оптимальная последовательность не считается расхождением.'}
        specs['run_file_hash_family']={'args':{'base':'Основание из проверяемого кода: 1..10^9.',
            'modulus':'Модуль из кода: 2..2^63-1.','word_length':'Длина поиска разных строк: 1..12.',
            'suffix':'Общий суффикс lowercase длиной 0..16, выбранный моделью.',
            'files':'Всего файлов: 2..40.','limit':'Число проверок: 1..128.','seed':'Целый seed.'},
            'description':'Найти новые разные строки с одинаковым полиномиальным хешем, продлить выбранным суффиксом, проверить разные размещения и переходы между ними. Коллизия сама по себе не успех: нужен семантический checker. Старые строки не загружаются.'}
        specs['run_file_scale']={'args':{'files':'Число файлов:1..1000.','length':'Длина каждого имени:1..2000.',
            'common_prefix':'Длина общего префикса:0..length-1. Суффикс должен вмещать files разных имён.',
            'queries':'Число запросов без перемещения:1..10.','seed':'Целый seed.'},
            'description':'Проверка стоимости подготовки на самостоятельно выбранном масштабе. Формирует уникальные имена и запросы к первому файлу (минимум 0), измеряет CPU без компиляции. Отдельный файловый контракт до 1000*2001 байт, вне лимита JSON stdin. Требует трёх согласованных измерений при проходящем эталоне, лимит 0,5 с CPU.'}
        return specs

    def call(self,name,args):
        if name=='select_skills':
            already=set(self.loaded);result=super().call(name,args)
            if 'task-strategy' in self.catalog and 'task-strategy' not in self.loaded:
                result['skills'].update(super().call(name,{'names':['task-strategy'],'reason':'Метод профиля файлового менеджера.'})['skills'])
            result['skills']={n:s for n,s in result['skills'].items() if n not in already}
            return result
        if name not in ('run_file_fuzz','run_file_permutations','run_file_hash_family','run_file_scale'):return super().call(name,args)
        self.validate_tool_call(name,args)
        if not self.selected:raise ValueError('Сначала select_skills')
        if name=='run_file_fuzz' and self._negative_fuzz>=2:
            budget(args,{'limit','seed'})
            return {'status':'fuzz_budget_exhausted','confirmed':False,
                    'detail':'Два случайных семейства уже дали отрицательные проверки. Выбери другой метод по коду: собственный stdin, перестановки, хеш-семейство или масштабная проверка CPU. Новые случайные seed в этой сессии не исполняются.'}
        if name=='run_file_scale':return self.scale(args)
        collision=None
        if name=='run_file_hash_family':cases,collision=hash_family(args)
        else:cases=fuzz_cases(args) if name=='run_file_fuzz' else permutation_cases(args)
        directory=self.run_dir/'families';directory.mkdir(exist_ok=True);artifact=directory/f'{uuid.uuid4().hex}.json'
        record={'tool':name,'parameters':args,'source_hashes':self.source_hashes,'checks':[]}
        if name=='run_file_hash_family':record['collision']=collision
        status='family_completed';found=None;started=time.monotonic()
        def flush():
            temporary=artifact.with_suffix('.tmp')
            temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n');temporary.replace(artifact)
        try:
            for value in cases:
                if time.monotonic()-started>12:status='family_time_budget';break
                check=self.call('run_pair',{'input':value});record['checks'].append({'input':value,'result':check});flush()
                if check.get('confirmed'):found=value;status='family_confirmed';break
        except BaseException:
            status='family_execution_error';raise
        finally:
            record['status']=status;flush()
        sample=[{'input':row['input'],'status':row['result']['status'],
                 'reference_stdout':row['result'].get('reference',{}).get('stdout','')[:600],
                 'checked_stdout':row['result'].get('checked',{}).get('stdout','')[:600]} for row in record['checks'][-2:]]
        result={'status':status,'confirmed':found is not None,'considered':len(record['checks']),
                'tested':sum(row['result']['status']!='duplicate_candidate' for row in record['checks']),
                'artifact':str(artifact),'sample':sample}
        if name=='run_file_fuzz' and found is None and any(row['result']['status']=='same' for row in record['checks']):
            self._negative_fuzz+=1
        if name=='run_file_hash_family':result['collision']=collision
        if found is not None:result['input']=found
        return result

    def scale(self,args):
        data=scale_input(args).encode();directory=self.run_dir/'scale';directory.mkdir(exist_ok=True)
        path=directory/f'{uuid.uuid4().hex}.in';path.write_bytes(data)
        commands=[self.runner.prepare(s) for s in [self.target.reference,self.target.wrong]]
        checks=[];record={'parameters':args,'source_hashes':self.source_hashes,'input_sha256':file_sha256(path),
                          'input_bytes':len(data),'checks':checks,'cpu_limit_seconds':.5}
        journal=path.with_suffix('.json')
        try:
            for _ in range(3):
                ref=measured_run(commands[0],path);other=measured_run(commands[1],path)
                check={'reference':ref,'checked':other,'confirmed':False,'optimal_costs':[0]*args['queries']}
                if (ref['status']!='ok' or ref['cpu_seconds']>.5 or ref['truncated_stdout'] or ref['truncated_stderr']
                        or not valid_output(data,ref['stdout'].encode())):check['status']='reference_error'
                elif other['status']=='timeout':check['status']='local_timeout'
                elif other['truncated_stdout'] or other['truncated_stderr']:check['status']='output_limit'
                elif other['status']=='runtime_error':check.update(status='runtime_error',confirmed=True)
                elif not valid_output(data,other['stdout'].encode()):check.update(status='different',confirmed=True)
                elif other['cpu_seconds']>.5:check.update(status='local_cpu_limit',confirmed=True)
                else:check['status']='same'
                checks.append(check);journal.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
                if not check['confirmed']:break
            stable=(len(checks)==3 and all(c['confirmed'] and c['status']==checks[0]['status']
                    and c['reference']['stdout']==checks[0]['reference']['stdout']
                    and c['checked']['stdout']==checks[0]['checked']['stdout']
                    and c['checked']['returncode']==checks[0]['checked']['returncode'] for c in checks))
            if not stable:return {'status':'scale_not_confirmed','checks':checks,'artifact':str(journal)}
            candidate=self.run_dir/f'{self.target.pair}.in';shutil.copyfile(path,candidate)
            evidence={'pair':self.target.pair,'scope':'local_only','source_hashes':self.source_hashes,
                      'input_sha256':record['input_sha256'],'checks':checks[1:],'skills':sorted(self.loaded),
                      'scale_parameters':args,'cpu_probe_artifact':str(journal)}
            (self.run_dir/'evidence.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
            self.saved=candidate;return {'status':'saved_locally','path':str(candidate),'evidence':evidence}
        finally:path.unlink()
