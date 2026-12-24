from __future__ import annotations

from collections import defaultdict, deque


class GraphError(ValueError): pass


def topological_order(nodes: list[dict[str, object]], execution_edges: list[dict[str, object]], subscriptions: list[dict[str, object]]) -> list[str]:
    ids = {str(n["id"]) for n in nodes}; indegree = {x: 0 for x in ids}; outgoing: defaultdict[str, set[str]] = defaultdict(set)
    for edge in [*execution_edges, *subscriptions]:
        src, dst = str(edge["sourceNodeId"]), str(edge["targetNodeId"])
        if src not in ids or dst not in ids: raise GraphError("dangling edge")
        if dst not in outgoing[src]: outgoing[src].add(dst); indegree[dst] += 1
    ready = deque(sorted(x for x, degree in indegree.items() if degree == 0)); result = []
    while ready:
        current = ready.popleft(); result.append(current)
        for dst in sorted(outgoing[current]):
            indegree[dst] -= 1
            if indegree[dst] == 0: ready.append(dst)
    if len(result) != len(ids): raise GraphError("cycle detected")
    return result
