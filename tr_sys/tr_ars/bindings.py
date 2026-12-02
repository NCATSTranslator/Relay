"""Read query bindings in the formats used by TRAPI 1.6 and 2.0."""


def binding_ids(binding):
    if isinstance(binding, dict):
        ids = binding.get("ids")
        return ids if isinstance(ids, list) else ()
    if isinstance(binding, list):
        return tuple(entry.get("id") if isinstance(entry, dict) else None for entry in binding)
    return ()


def result_key(result):
    """Identify a result by the IDs assigned to each query node."""
    node_bindings = result.get("node_bindings")
    if not isinstance(node_bindings, dict) or not node_bindings:
        return None

    key = []
    for query_node, binding in sorted(node_bindings.items()):
        ids = binding_ids(binding)
        if not ids or any(not isinstance(identifier, str) or not identifier for identifier in ids):
            return None
        key.append((query_node, frozenset(ids)))
    return tuple(key)
