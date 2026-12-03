"""Локальные адаптеры задач; неизвестные контракты не считаются проверенными."""
from checks import InvalidInput, SUPPORTED_PROBLEMS, validate_input, _valid_tournament_output


class UnsupportedValidation(ValueError):
    pass


def cross(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


def on_segment(a, b, p):
    return cross(a,b,p) == 0 and all(min(a[k],b[k]) <= p[k] <= max(a[k],b[k]) for k in (0,1))


def intersects(a,b,c,d):
    return (any((on_segment(a,b,c), on_segment(a,b,d), on_segment(c,d,a), on_segment(c,d,b)))
            or (cross(a,b,c)*cross(a,b,d) < 0 and cross(c,d,a)*cross(c,d,b) < 0))


def polygon(data):
    try:
        lines = [list(map(int, line.split())) for line in data.decode('ascii').splitlines()]
    except (ValueError, UnicodeError) as error:
        raise InvalidInput('ожидались целые координаты') from error
    if not lines or len(lines[0]) != 3:
        raise InvalidInput('ожидались N, x, y')
    n,x,y = lines[0]
    if not 1 <= n <= 90000 or len(lines) != n+1 or any(len(v) != 2 for v in lines[1:]):
        raise InvalidInput('неверное число вершин или строк')
    if any(abs(v) > 10000 for line in [lines[0][1:],*lines[1:]] for v in line):
        raise InvalidInput('координаты вне диапазона')
    if n > 300:
        raise UnsupportedValidation('проверка простоты многоугольника ограничена 300 вершинами')
    points = [tuple(p) for p in lines[1:]]
    if len(set(points)) != n:
        raise InvalidInput('повторяющиеся вершины не поддерживаются')
    edges = list(zip(points, points[1:]+points[:1]))
    if n >= 3:
        if sum(a[0]*b[1]-b[0]*a[1] for a,b in edges) == 0:
            raise InvalidInput('вырожденный многоугольник не поддерживается')
        for i,(a,b) in enumerate(edges):
            c = points[(i+2)%n]
            if cross(a,b,c) == 0 and sum((a[k]-b[k])*(c[k]-b[k]) for k in (0,1)) > 0:
                raise InvalidInput('перекрывающиеся соседние рёбра')
            for j in range(i+1,n):
                if j == i+1 or (i == 0 and j == n-1):
                    continue
                if intersects(a,b,*edges[j]):
                    raise InvalidInput('самопересечение')
    p=(x,y)
    if any(on_segment(a,b,p) for a,b in edges):
        return b'YES'
    count=0
    for a,b in edges:
        if (a[1] > y) != (b[1] > y):
            value=cross(a,b,p)
            count += (value > 0) if b[1] > a[1] else (value < 0)
    return b'YES' if count%2 else b'NO'


def validate(problem, data):
    if problem == 3:
        from file_manager_check import parse_input
        parse_input(data)
    elif problem == 10:
        polygon(data)
    elif problem in SUPPORTED_PROBLEMS:
        validate_input(problem,data)
    else:
        raise UnsupportedValidation(f'для задачи {problem} ещё нет проверенного адаптера')


def valid_output(problem,data,output,reference):
    if problem == 3:
        from file_manager_check import valid_output as file_manager_output
        return file_manager_output(data,output)
    if problem == 7:
        return _valid_tournament_output(data,output)
    if problem == 10:
        return output.split() == [polygon(data)]
    return output.split() == reference.split()
