"""Evaluation securisee de formules ecrites par l'utilisateur.

Remplace ``eval`` pour les generateurs ``expression`` : l'arbre AST est
parcours et seuls les noeuds autorises (arithmetique, comparaisons, appels de
fonctions de la liste blanche) sont executes. Tout le reste — attributs,
indices, comprehensions, literals complexes, mots-cles — leve ``ValueError``.
"""

from __future__ import annotations

import ast
import operator
from typing import Any, Dict

# Fonctions mises a la disposition des formules, toujours disponibles.
SAFE_FUNCTIONS: Dict[str, Any] = {
    "abs": abs, "min": min, "max": max, "round": round, "int": int,
    "float": float, "bool": bool, "pow": pow, "sum": sum, "len": len,
}

_BINOS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CMPOS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
    ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge,
}


def safe_eval(expr: str, namespace: Dict[str, Any]) -> Any:
    """Evalue une expression arithmetique avec ``namespace`` comme variables.

    Les fonctions de ``SAFE_FUNCTIONS`` sont fusionnees sous le namespace.
    Leve ``ValueError`` si la formule est invalide ou contient une
    construction hors liste blanche.
    """
    try:
        arbre = ast.parse(expr, mode="eval").body
    except SyntaxError as exc:
        raise ValueError(f"Formule invalide : {exc.msg}") from exc
    return _eval(arbre, {**SAFE_FUNCTIONS, **namespace})


def _eval(noeud: ast.AST, ns: Dict[str, Any]) -> Any:
    if isinstance(noeud, ast.Constant) and type(noeud.value) in (int, float, str, bool, type(None)):
        return noeud.value
    if isinstance(noeud, ast.Name):
        if noeud.id in ns:
            return ns[noeud.id]
        raise ValueError(f"Variable inconnue : '{noeud.id}'")
    if isinstance(noeud, ast.BinOp) and type(noeud.op) in _BINOS:
        return _BINOS[type(noeud.op)](_eval(noeud.left, ns), _eval(noeud.right, ns))
    if isinstance(noeud, ast.UnaryOp) and type(noeud.op) in _UNARY:
        return _UNARY[type(noeud.op)](_eval(noeud.operand, ns))
    if isinstance(noeud, ast.Compare) and all(type(o) in _CMPOS for o in noeud.ops):
        gauche = _eval(noeud.left, ns)
        for operateur, comparateur in zip(noeud.ops, noeud.comparators):
            droite = _eval(comparateur, ns)
            if not _CMPOS[type(operateur)](gauche, droite):
                return False
            gauche = droite
        return True
    if isinstance(noeud, ast.BoolOp):
        if isinstance(noeud.op, ast.And):
            resultat: Any = True
            for valeur in noeud.values:
                resultat = _eval(valeur, ns)
                if not resultat:
                    return resultat
            return resultat
        resultat = False
        for valeur in noeud.values:
            resultat = _eval(valeur, ns)
            if resultat:
                return resultat
        return resultat
    if isinstance(noeud, ast.IfExp):
        return _eval(noeud.body, ns) if _eval(noeud.test, ns) else _eval(noeud.orelse, ns)
    if isinstance(noeud, ast.Tuple):
        return tuple(_eval(e, ns) for e in noeud.elts)
    if isinstance(noeud, ast.List):
        return [_eval(e, ns) for e in noeud.elts]
    if isinstance(noeud, ast.Call) and isinstance(noeud.func, ast.Name):
        func = ns.get(noeud.func.id)
        if not callable(func):
            raise ValueError(f"Fonction inconnue : '{noeud.func.id}'")
        return func(*[_eval(a, ns) for a in noeud.args])
    if (isinstance(noeud, ast.Attribute)
            and isinstance(noeud.value, ast.Name) and noeud.value.id in ("math", "random")):
        module = ns.get(noeud.value.id)
        objet = getattr(module, noeud.attr, None) if module is not None else None
        est_nombre = isinstance(objet, float) and not isinstance(objet, bool)
        origine = getattr(objet, "__module__", "")
        est_fonction = callable(objet) and origine in ("math", "random", "_random", "builtins")
        if est_nombre or est_fonction:
            return objet
    if (isinstance(noeud, ast.Call) and isinstance(noeud.func, ast.Attribute)
            and isinstance(noeud.func.value, ast.Name)
            and noeud.func.value.id in ("math", "random") and not noeud.keywords):
        func = _eval(noeud.func, ns)
        if callable(func):
            return func(*[_eval(a, ns) for a in noeud.args])
    raise ValueError(f"Construction non autorisee dans la formule : {type(noeud).__name__}")
