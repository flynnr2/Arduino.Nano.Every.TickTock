"""Selective deployment boundaries for storage, analysis and acquisition.

The planner checks the complete package inventory. These additional checks
compare verified installed code without importing it. They limit the scope of
reviewed changes, not their semantics. Behaviour still needs tests and review.
"""
import ast


def _calculations(block):
    """Ignore local calculations but retain dependencies and published fields."""
    # Keep a structural inventory so an edit cannot simply add a writer, a new
    # import or a new status schema inside an otherwise eligible helper.
    retained = []
    for statement in block.body:
        for node in ast.walk(statement):
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Return)):
                retained.append(node)
            elif isinstance(node, ast.Call):
                if not (isinstance(node.func, ast.Name) and node.func.id in {'isinstance', 'type'}):
                    retained.append(node.func)
                retained.extend(node.keywords)
            elif isinstance(node, (ast.Attribute, ast.Subscript)) and not isinstance(node.ctx, ast.Load):
                retained.append(node)
    block.body = [ast.Expr(ast.Constant(ast.dump(node))) for node in retained]


def _interval(node, maximum):
    """Allow minute-scale reconciliation up to the existing safety backstop."""
    value = node.value
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Mult):
        if not all(isinstance(n, ast.Constant) and type(n.value) is int for n in (value.left, value.right)):
            raise ValueError('Reconciliation interval must be a constant')
        value = ast.Constant(value.left.value * value.right.value)
    if not (isinstance(value, ast.Constant) and type(value.value) is int and 60 <= value.value <= maximum):
        raise ValueError(f'Reconciliation interval must be between 60 and {maximum} seconds')
    node.value = ast.Constant(0)


def _storage(tree):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == '_live_inputs':
            _calculations(node)
        elif isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ['RECONCILE_SECONDS']:
            _interval(node, 1800)


def _analysis(tree):
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == 'Analysis':
            for method in node.body:
                if isinstance(method, ast.FunctionDef) and method.name == '_discovery_hint':
                    _calculations(method)
        elif isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ['RECONCILE_SECONDS']:
            _interval(node, 300)
        elif isinstance(node, ast.FunctionDef) and node.name == 'run_analysis':
            # Preserve the backlog test, catch-up delay, observer and transaction loop.
            for call in ast.walk(node):
                if (isinstance(call, ast.Call) and ast.unparse(call.func) == 'stop.wait'
                        and len(call.args) == 1 and isinstance(call.args[0], ast.IfExp)):
                    idle = call.args[0].orelse
                    if not (isinstance(idle, ast.Constant) and type(idle.value) in (int, float)
                            and .25 <= idle.value <= 2):
                        raise ValueError('Analysis idle wait must be between 0.25 and 2 seconds')
                    call.args[0].orelse = ast.Constant(0)


def _gps(tree):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in {
                '_integer', '_age', 'parse_gpsd_poll', '_has_sky_view'}:
            _calculations(node)


def _enrichment(tree):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'environment_snapshot':
            # Keep the as-of cutoff, history fallback and sensor field list exact.
            for loop in node.body:
                if isinstance(loop, ast.For) and ast.unparse(loop.target) == '(device, names)':
                    _calculations(loop)


def _compare(module, policy, old_release, release, old, candidate):
    from component_deployment import verified_tree
    source = 'pi/pendulum_pi/' + module
    if old['source'].get(source) == candidate['source'].get(source):
        return

    def contract(root, manifest):
        try:
            tree = verified_tree(root, manifest, source)
        except (KeyError, OSError, SyntaxError, TypeError) as error:
            raise ValueError(f'Cannot verify installed {module}') from error
        policy(tree)
        return ast.dump(tree)

    if contract(old_release, old) != contract(release, candidate):
        raise ValueError(f'{module} differs outside approved worker implementation')


def storage_contract(old_release, release, old, candidate):
    _compare('storage.py', _storage, old_release, release, old, candidate)


def analysis_contract(old_release, release, old, candidate):
    _compare('analysis.py', _analysis, old_release, release, old, candidate)


def acquire_contract(old_release, release, old, candidate):
    _compare('gps_health.py', _gps, old_release, release, old, candidate)
    _compare('service.py', _enrichment, old_release, release, old, candidate)
