#!/opt/homebrew/bin/python3.13
"""Names that resolve to nothing in diskmasher.py and dm/: not defined in the module, not
imported, not a builtin. Python finds these only when the line runs; this finds them by
reading the code (ast). Run by tests/test_names.py; from the shell:

    tools/check_names.py

Also checks that every `module.name` a module reaches in a sibling exists there. Kept from
the package split's tool (2026-12-08), where it found the Create image dialog's NameError."""
import ast
import builtins
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REST = os.path.join(REPO, "diskmasher.py")
PKG = os.path.join(REPO, "dm")


def _bound_in(nodes):
    """Names a function body binds (excluding nested scopes' insides), and its globals."""
    bound, glob = set(), set()

    def visit(n):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(n.name)
            for dec in n.decorator_list:
                visit(dec)
            if not isinstance(n, ast.ClassDef):
                for dflt in n.args.defaults + [x for x in n.args.kw_defaults if x]:
                    visit(dflt)
            return
        if isinstance(n, ast.Lambda):
            for dflt in n.args.defaults:
                visit(dflt)
            return
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            visit(n.generators[0].iter)
            return
        if isinstance(n, ast.Global):
            glob.update(n.names)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                bound.add((a.asname or a.name).split(".")[0])
        for c in ast.iter_child_nodes(n):
            visit(c)

    for n in nodes:
        visit(n)
    return bound - glob, glob


def _args(a):
    return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs} | \
           ({a.vararg.arg} if a.vararg else set()) | ({a.kwarg.arg} if a.kwarg else set())


def global_names(tree):
    """[(Name node, is_store)] for every name that resolves to a module global, and
    [ast.Global] statements."""
    out, globals_ = [], []

    def walk(n, scopes):
        # scopes: list of sets of local names, innermost last (function-like scopes only)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in n.decorator_list:
                walk(dec, scopes)
            for dflt in n.args.defaults + [x for x in n.args.kw_defaults if x]:
                walk(dflt, scopes)
            for ann in [x.annotation for x in n.args.args if x.annotation] + ([n.returns] if n.returns else []):
                walk(ann, scopes)
            local, _ = _bound_in(n.body)
            inner = scopes + [local | _args(n.args)]
            for c in n.body:
                walk(c, inner)
            return
        if isinstance(n, ast.Lambda):
            for dflt in n.args.defaults:
                walk(dflt, scopes)
            walk(n.body, scopes + [_args(n.args)])
            return
        if isinstance(n, ast.ClassDef):
            for x in n.decorator_list + n.bases + [k.value for k in n.keywords]:
                walk(x, scopes)
            # The class body's own names are visible only to the class body itself.
            local, _ = _bound_in(n.body)
            for c in n.body:
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk(c, scopes)
                else:
                    walk(c, scopes + [local])
            return
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            walk(n.generators[0].iter, scopes)
            targets = set()
            for g in n.generators:
                for t in ast.walk(g.target):
                    if isinstance(t, ast.Name):
                        targets.add(t.id)
            inner = scopes + [targets]
            for i, g in enumerate(n.generators):
                walk(g.target, inner)
                if i:
                    walk(g.iter, inner)
                for cond in g.ifs:
                    walk(cond, inner)
            for part in ([n.key, n.value] if isinstance(n, ast.DictComp) else [n.elt]):
                walk(part, inner)
            return
        if isinstance(n, ast.Global):
            globals_.append(n)
        if isinstance(n, ast.Name):
            if not any(n.id in s for s in scopes):
                out.append((n, isinstance(n.ctx, (ast.Store, ast.Del))))
            return
        for c in ast.iter_child_nodes(n):
            walk(c, scopes)

    for stmt in tree.body:
        walk(stmt, [])
    return out, globals_


def defined_names(stmts):
    """Names the given top-level statements define."""
    names = set()
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(s.name)
        elif isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for t in (s.targets if isinstance(s, ast.Assign) else [s.target]):
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        names.add(x.id)
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            for a in s.names:
                names.add((a.asname or a.name).split(".")[0])
    return names


def dm_modules():
    return sorted(f[:-3] for f in os.listdir(PKG) if f.endswith(".py") and f != "__init__.py") \
        if os.path.isdir(PKG) else []


def check(out=print):
    bad = 0
    files = [REST] + [os.path.join(PKG, m + ".py") for m in dm_modules()]
    for path in files:
        src = open(path).read()
        tree = ast.parse(src)
        defined = defined_names(tree.body) | set(dir(builtins)) | {"__file__", "__name__", "__doc__"}
        # names bound by top-level control flow (if/try/for/with at module level)
        for s in tree.body:
            if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for x in ast.walk(s):
                    if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                        defined.add(x.id)
        refs, globs = global_names(tree)
        for g in globs:
            defined.update(g.names)
        missing = sorted({(n.id, n.lineno) for n, store in refs if not store and n.id not in defined})
        for name, line in missing:
            out(f"{os.path.relpath(path, REPO)}:{line}: undefined {name}")
            bad += 1
        # dm.<module>.<name> references that don't exist
        mods = {m: defined_names(ast.parse(open(os.path.join(PKG, m + '.py')).read()).body) for m in dm_modules()}
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in mods \
                    and n.value.id in defined and n.attr not in mods[n.value.id]:
                out(f"{os.path.relpath(path, REPO)}:{n.lineno}: dm.{n.value.id} has no {n.attr}")
                bad += 1
    out("check: OK" if not bad else f"check: {bad} problems")
    return bad


if __name__ == "__main__":
    sys.exit(1 if check() else 0)
