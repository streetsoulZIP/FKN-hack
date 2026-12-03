"""Независимая семантическая проверка малых входов файлового менеджера."""
import heapq
import re


def parse_input(data):
    from local_validation import InvalidInput, UnsupportedValidation
    try:
        lines=data.decode('ascii').splitlines()
        n=int(lines[0])
        if not 1 <= n <= 1000 or len(lines) != n+3:
            raise ValueError
        names=lines[1:n+1]
        if any(not re.fullmatch('[a-z]{1,2000}',s) for s in names) or len(set(names)) != n:
            raise ValueError
        k=int(lines[n+1])
        targets=list(map(int,lines[n+2].split()))
        if not 1 <= k <= 10 or len(targets)!=k or any(not 1 <= t <= n for t in targets):
            raise ValueError
    except (ValueError,UnicodeError,IndexError) as error:
        raise InvalidInput('нарушен формат или ограничения файлового менеджера') from error
    # Для последовательности без перемещений минимум независимо известен: 0.
    # Ей не нужен дорогой граф, даже при максимальном числе файлов.
    if (n > 40 or max(map(len,names)) > 200) and any(t != 1 for t in targets):
        raise UnsupportedValidation('семантический checker задачи 3 ограничен N<=40 и длиной имени<=200')
    return names,[t-1 for t in targets]


def graph(names):
    n=len(names)
    adjacency=[]
    for start in range(n):
        edges={(start+1)%n:1,(start-1)%n:1}
        seen=set()
        for offset in range(n):
            dest=(start+offset)%n
            for length in range(1,len(names[dest])+1):
                prefix=names[dest][:length]
                if prefix not in seen:
                    seen.add(prefix)
                    cost=length+1
                    edges[dest]=min(edges.get(dest,cost),cost)
        adjacency.append(edges)
    return adjacency


def distance(adjacency,start,target):
    dist=[10**9]*len(adjacency)
    dist[start]=0
    queue=[(0,start)]
    while queue:
        cost,v=heapq.heappop(queue)
        if cost != dist[v]:
            continue
        if v == target:
            return cost
        for w,weight in adjacency[v].items():
            alt=cost+weight
            if alt < dist[w]:
                dist[w]=alt
                heapq.heappush(queue,(alt,w))


def valid_output(data,output):
    names,targets=parse_input(data)
    if all(t == 0 for t in targets):
        try:
            lines=output.decode('ascii').splitlines()
            return len(lines)==len(targets) and all(int(line)==0 for line in lines)
        except (ValueError,UnicodeError):
            return False
    adjacency=graph(names)
    try:
        lines=output.decode('ascii').splitlines()
        cursor=0
        pos=0
        for target in targets:
            count=int(lines[pos])
            pos+=1
            if count != distance(adjacency,cursor,target) or count < 0 or len(lines)-pos < count:
                return False
            keys=lines[pos:pos+count]
            pos+=count
            i=0
            while i < len(keys):
                key=keys[i]
                i+=1
                if key in ('up','down'):
                    cursor=(cursor+(1 if key=='down' else -1))%len(names)
                elif key == 'Alt':
                    prefix=''
                    while i < len(keys) and re.fullmatch('[a-z]',keys[i]):
                        prefix+=keys[i]
                        i+=1
                    if not prefix:
                        return False
                    for offset in range(len(names)):
                        dest=(cursor+offset)%len(names)
                        if names[dest].startswith(prefix):
                            cursor=dest
                            break
                else:
                    return False
            if cursor != target:
                return False
        return pos == len(lines)
    except (ValueError,UnicodeError,IndexError):
        return False
