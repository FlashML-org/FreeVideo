"""What a plugin brings, by what its plugin.json holds and not by what it says of itself: the kinds the plugins page sorts
by and the detail page lists. In this order, each once: node, model, acceleration, workflow, skill, interface.

holds() says how many of each, for the detail page: also before it is installed, so the nodes are counted by reading the engine file and
never by running it. Where that cannot be told for certain the number is left out, and the page names the kind alone."""
import ast

ORDER = ('node', 'model', 'acceleration', 'workflow', 'skill', 'interface')
HELD = dict(model='video_models', acceleration='accelerations', workflow='workflows', skill='skills')
MOST = 1000


def of(value):
    """[kind] of a manifest as written; [] for one that brings none of them."""
    if not isinstance(value, dict):
        return []
    kinds, web = value.get('kinds'), value.get('web')
    kinds = kinds if isinstance(kinds, list) else []
    brings = {name for name, key in HELD.items() if isinstance(value.get(key), list) and value[key]} | {kind for kind in ('node', 'model') if kind in kinds}
    if isinstance(web, dict) and web.get('entry'):
        brings.add('interface')
    return [name for name in ORDER if name in brings]


def problem_of(adds):
    """What is wrong with the field in the list, or None."""
    return None if isinstance(adds, list) and adds and adds == [name for name in ORDER if name in adds] else 'adds must be those of %s that it brings, in this order' % ', '.join(ORDER)


def holds(value, engine=None):
    """{kind: how many} of what `of` names, without those that cannot be counted. engine: the text of its engine file."""
    out = {}
    for kind in of(value):
        rows = value.get(HELD.get(kind))
        if kind == 'skill' and isinstance(rows, list):       # ways to word a prompt, and ways of working for the AI assistant, each by its number
            rows, guides = ([row for row in rows if (isinstance(row, dict) and row.get('for') == 'assistant') is which] for which in (False, True))
            if 0 < len(guides) <= MOST:
                out['guide'] = len(guides)
        count = len(rows) if isinstance(rows, list) and rows else _nodes(engine) if kind == 'node' else None
        if count and count <= MOST:
            out[kind] = count
    return out


def holds_problem(holds, adds):
    """What is wrong with the field in the list, or None."""
    good = isinstance(holds, dict) and holds and isinstance(adds, list) and all((kind if kind != 'guide' else 'skill') in adds and type(count) is int and 0 < count <= MOST for kind, count in holds.items())
    return None if good else 'holds must give, for kinds that adds names, how many of each'


def _nodes(text):
    """How many nodes register(api) adds, or None when its text does not settle it: one that depends on a condition, on a loop over
    something that is not written out there, or is added by another function."""
    try:
        tree = ast.parse(text or '')
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    start = next((one for one in tree.body if isinstance(one, ast.FunctionDef) and one.name == 'register' and one.args.args), None)
    if start is None:
        return None
    api = start.args.args[0].arg
    calls = lambda part: sum(isinstance(one, ast.Call) and isinstance(one.func, ast.Attribute) and one.func.attr == 'node'  # noqa: E731
                             and isinstance(one.func.value, ast.Name) and one.func.value.id == api for one in ast.walk(part))
    if any(isinstance(one, ast.Call) and any(isinstance(given, ast.Name) and given.id == api for given in [*one.args, *(word.value for word in one.keywords)])
           or isinstance(one, ast.Assign) and isinstance(one.value, (ast.Name, ast.Attribute)) and api in {part.id for part in ast.walk(one.value) if isinstance(part, ast.Name)}
           for one in ast.walk(start)):
        return None         # handed on: what is added there is not seen here
    if calls(tree) != calls(start):
        return None

    def of_rows(rows):
        total = 0
        for row in rows:
            if not calls(row):
                continue
            if isinstance(row, ast.For) and isinstance(row.iter, (ast.Tuple, ast.List)) and not calls(row.iter) and not row.orelse \
                    and not any(isinstance(one, (ast.Starred, ast.Break, ast.Continue, ast.Return)) for one in [*row.iter.elts, *ast.walk(row)]):
                inside = of_rows(row.body)
                if inside is None:
                    return None
                total += inside * len(row.iter.elts)
            elif isinstance(row, ast.With):
                inside = of_rows(row.body)
                if inside is None:
                    return None
                total += inside
            elif isinstance(row, (ast.Expr, ast.Assign)) and not any(isinstance(one, (ast.IfExp, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Lambda, ast.BoolOp))
                                                                     and calls(one) for one in ast.walk(row)):
                total += calls(row)
            elif isinstance(row, ast.FunctionDef) and calls(row) == sum(calls(one) for one in row.decorator_list):
                total += calls(row)
            else:
                return None
        return total
    if any(isinstance(one, ast.Return) for row in start.body if not isinstance(row, (ast.FunctionDef, ast.ClassDef)) for one in ast.walk(row)):
        return None         # it may end before the last of them
    return of_rows(start.body) or None
