#!/opt/homebrew/bin/python3.13
"""Move top-level code from diskmasher.py into the dm/ package, one section at a time
(the package split, 2026-12-08). Temporary: delete once the split is done.

    tools/split_package.py move <module> <first>-<last> [<first>-<last>…]
    tools/split_package.py check

`move` takes the top-level statements of diskmasher.py that lie wholly within the line
ranges (with the comments between them; a range may not cut a statement) into dm/<module>.py, appending if it exists. Code
left in diskmasher.py that uses a moved name then says `<module>.<name>`: cross-module
references always go through the module, so a global rebound at run time (DRIVE,
RESET_COUNT…) has one home, and a test that patches a name patches the code that uses it.
`global X` for a moved X is dropped (the assignment becomes `<module>.X = …`). Moved code
may use only names from dm/ modules (moved earlier: leaves first), never diskmasher.py's.

`check` parses every module and lists names that resolve to nothing: not defined in the
module, not imported, not a builtin.

The rewriting works on the parsed code (ast), so strings, comments and attributes are left
alone, and a local variable that happens to share a moved name isn't touched."""
import ast
import builtins
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REST = os.path.join(REPO, "diskmasher.py")
PKG = os.path.join(REPO, "dm")


# --- scope analysis: which Name nodes refer to module globals ---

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


# --- text edits by position (ast columns are UTF-8 byte offsets) ---

def apply_edits(src, edits):
    """edits: [(line, col_start, col_end, new text)], 1-based lines, byte columns."""
    lines = src.split("\n")
    blines = [l.encode() for l in lines]
    for line, c0, c1, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        b = blines[line - 1]
        blines[line - 1] = b[:c0] + text.encode() + b[c1:]
    return "\n".join(b.decode() for b in blines)


def qualify(src, names, module):
    """Rewrite global references to `names` in src as `module.name`; drop them from
    `global` statements (a statement left empty goes, with its line)."""
    tree = ast.parse(src)
    refs, globs = global_names(tree)
    edits = [(n.lineno, n.col_offset, n.end_col_offset, f"{module}.{n.id}") for n, _ in refs if n.id in names]
    drop_lines = []
    for g in globs:
        keep = [x for x in g.names if x not in names]
        if keep == g.names:
            continue
        if keep:
            edits.append((g.lineno, g.col_offset, g.end_col_offset, "global " + ", ".join(keep)))
        else:
            line = src.split("\n")[g.lineno - 1]
            if line.strip().startswith("global") and g.end_lineno == g.lineno:
                drop_lines.append(g.lineno)
            else:
                edits.append((g.lineno, g.col_offset, g.end_col_offset, "pass"))
    out = apply_edits(src, edits).split("\n")
    for ln in sorted(drop_lines, reverse=True):
        del out[ln - 1]
    out = "\n".join(out)
    # Every `module.x` must reach the module: a local variable named like the module would
    # shadow it (`drive = drive or drive.DRIVE`).
    t2 = ast.parse(out)
    glob_ids = {id(n) for n, _ in global_names(t2)[0]}
    shadowed = sorted({n.value.lineno for n in ast.walk(t2) if isinstance(n, ast.Attribute)
                       and isinstance(n.value, ast.Name) and n.value.id == module
                       and id(n.value) not in glob_ids})
    if shadowed:
        sys.exit(f"a local named {module!r} would shadow the module at lines {shadowed}")
    return out


def unqualify(src, module):
    """`module.name` → `name` (code moving into that module)."""
    tree = ast.parse(src)
    edits = [(n.lineno, n.col_offset, n.end_col_offset, n.attr) for n in ast.walk(tree)
             if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == module]
    return apply_edits(src, edits)


# --- imports ---

STDLIB = ["configparser", "glob", "hashlib", "json", "math", "os", "pty", "re", "shutil",
          "subprocess", "sys", "tempfile", "threading", "time"]
TK = [("tk", "import tkinter as tk"), ("ttk", "from tkinter import ttk"),
      ("messagebox", "from tkinter import messagebox"), ("simpledialog", "from tkinter import simpledialog"),
      ("tkfont", "from tkinter import font as tkfont")]


def dm_modules():
    return sorted(f[:-3] for f in os.listdir(PKG) if f.endswith(".py") and f != "__init__.py") \
        if os.path.isdir(PKG) else []


def import_block(body, own=None):
    """The imports a module body needs: stdlib, tkinter, and dm siblings it names."""
    used = {n.id for n in ast.walk(ast.parse(body)) if isinstance(n, ast.Name)}
    lines = [f"import {m}" for m in STDLIB if m in used]
    tk_lines = [line for name, line in TK if name in used]
    sib = [m for m in dm_modules() + ([own] if own and own not in dm_modules() else [])
           if m != own and m in used]
    out = "\n".join(lines)
    if tk_lines:
        out += ("\n" if out else "") + "\n".join(tk_lines)
    if sib:
        out += ("\n\n" if out else "") + "\n".join(f"from dm import {m}" for m in sib)
    return out


def _split_module(src):
    """(docstring+imports header text, body text) of a dm module: the header ends at the
    last top-level import before any other statement."""
    tree = ast.parse(src)
    end = 0
    for s in tree.body:
        if isinstance(s, (ast.Import, ast.ImportFrom)) or \
                (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s is tree.body[0]):
            end = s.end_lineno
        else:
            break
    lines = src.split("\n")
    doc = ""
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        doc = "\n".join(lines[:tree.body[0].end_lineno])
    return doc, "\n".join(lines[end:]).strip("\n")


def write_module(module, doc, body):
    path = os.path.join(PKG, module + ".py")
    text = (doc.rstrip() + "\n" if doc else "")
    imports = import_block(body, module)
    if imports:
        text += imports + "\n"
    text += "\n\n" + body.strip("\n") + "\n"
    with open(path, "w") as f:
        f.write(text)


# --- commands ---

def move(module, ranges):
    """ranges: [(first, last)], 1-based line numbers of diskmasher.py as it is now."""
    os.makedirs(PKG, exist_ok=True)
    init = os.path.join(PKG, "__init__.py")
    if not os.path.exists(init):
        with open(init, "w") as f:
            f.write('"""Diskmasher\'s code; ./diskmasher.py starts it. One module per area."""\n')
    src = open(REST).read()
    tree = ast.parse(src)
    stmts, spans = [], []
    for first, last in sorted(ranges):
        got = [s for s in tree.body if s.lineno >= first and s.end_lineno <= last]
        if not got:
            sys.exit(f"nothing to move in {first}–{last}")
        if any(getattr(s, "decorator_list", None) and s.decorator_list[0].lineno < first for s in got):
            sys.exit(f"{first}–{last} cuts a decorator")
        cut = [s for s in tree.body if s not in got and s.lineno <= last and s.end_lineno >= first]
        if cut:
            sys.exit(f"{first}–{last} cuts the statement at line {cut[0].lineno}")
        stmts += got
        spans.append((first, max(last, max(s.end_lineno for s in got))))
    if any(isinstance(s, (ast.Import, ast.ImportFrom)) for s in stmts):
        sys.exit("a range holds imports; leave them in diskmasher.py")
    names = defined_names(stmts)
    lines = src.split("\n")
    block = "\n\n\n".join("\n".join(lines[lo - 1:hi]).strip("\n") for lo, hi in spans)
    gone = {n for lo, hi in spans for n in range(lo, hi + 1)}
    rest = "\n".join(l for n, l in enumerate(lines, 1) if n not in gone)

    # What the moved code needs from diskmasher.py must already be in dm/.
    rest_names = defined_names([s for s in tree.body if s not in stmts]) - \
        defined_names([s for s in tree.body if isinstance(s, (ast.Import, ast.ImportFrom))])
    blk_tree = ast.parse(block)
    refs, _ = global_names(blk_tree)
    need = sorted({n.id for n, _ in refs if n.id in rest_names and n.id not in names})
    if need:
        sys.exit(f"the moved code uses names still in diskmasher.py: {', '.join(need)}")

    rest = qualify(rest, names, module)         # exits on a problem: nothing written yet
    path = os.path.join(PKG, module + ".py")
    if os.path.exists(path):
        doc, body = _split_module(open(path).read())
        body = body + "\n\n\n" + unqualify(block, module)
    else:
        doc, body = f'"""{module}: moved from diskmasher.py (the package split, 2026-12-08)."""', \
            unqualify(block, module)
    write_module(module, doc, body)
    rt = ast.parse(rest)
    if not any(isinstance(s, ast.ImportFrom) and s.module == "dm" and any(a.name == module for a in s.names)
               for s in rt.body):
        last_imp = max(s.end_lineno for s in rt.body if isinstance(s, (ast.Import, ast.ImportFrom)))
        rl = rest.split("\n")
        rl.insert(last_imp, f"from dm import {module}")
        rest = "\n".join(rl)
    with open(REST, "w") as f:
        f.write(rest)
    print(f"moved {len(stmts)} statements ({len(names)} names) to dm/{module}.py")


def check():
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
            print(f"{os.path.relpath(path, REPO)}:{line}: undefined {name}")
            bad += 1
        # dm.<module>.<name> references that don't exist
        mods = {m: defined_names(ast.parse(open(os.path.join(PKG, m + '.py')).read()).body) for m in dm_modules()}
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in mods \
                    and n.value.id in defined and n.attr not in mods[n.value.id]:
                print(f"{os.path.relpath(path, REPO)}:{n.lineno}: dm.{n.value.id} has no {n.attr}")
                bad += 1
    print("check: OK" if not bad else f"check: {bad} problems")
    return bad


if __name__ == "__main__":
    if sys.argv[1:2] == ["move"] and len(sys.argv) >= 4:
        move(sys.argv[2], [tuple(int(x) for x in r.split("-")) for r in sys.argv[3:]])
    elif sys.argv[1:2] == ["check"]:
        sys.exit(1 if check() else 0)
    else:
        sys.exit(__doc__)
