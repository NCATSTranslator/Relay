import math
import logging
import os

from .bindings import result_key


logger = logging.getLogger(__name__)


def _get_enabled():
    return os.getenv("ARS_RRF_ENABLED", "true").strip().lower() == "true"


def _parse_ranker_weights():
    default_weights = {
        "infores:shepherd-bte": 0.9,
        "infores:shepherd-aragorn": 0.9,
        "infores:shepherd-arax": 0.1
    }

    try:
        aragorn_weight = float(
            os.getenv("ARS_RRF_ARAGORN_WEIGHT", default_weights["infores:shepherd-aragorn"])
        )
        if not math.isfinite(aragorn_weight) or aragorn_weight < 0 or aragorn_weight > 1:
            raise ValueError("ARAGORN weight must be between 0 and 1")

        return {
            "infores:shepherd-aragorn": aragorn_weight,
            "infores:shepherd-arax": round(1.0 - aragorn_weight, 8),
            "infores:shepherd-bte": aragorn_weight
        }
    
    except ValueError as e:
        logger.warning(
            f"Invalid environment variable ARS_RRF_ARAGORN_WEIGHT set; using default weights "
            f"0.9 and 0.1, respectively: {e}"
        )
        return default_weights


def _get_c_value():
    default_c = 40
    rrf_c = str(os.getenv("ARS_RRF_C", default_c))
    try:
        c_value = int(rrf_c)
        if c_value < 0:
            raise ValueError("C must be non-negative")
        
        return c_value
    
    except Exception as e:
        logger.warning(f"Invalid environment variable ARS_RRF_C set; using default {default_c}: {e}")
        return default_c


def get_config():
    return {
        "enabled": _get_enabled(),
        "weights": _parse_ranker_weights(),
        "c_value": _get_c_value()
    }


def configured_source(inforesid, agent_name, weights):
    if inforesid:
        source = str(inforesid).strip().lower()
        if source in weights:
            return source

    if agent_name:
        source = str(agent_name).strip().lower()
        if source in weights:
            return source
        if source.startswith("ara-"):
            source = "infores:" + source[4:]
            if source in weights:
                return source

    return None


def _rank_map_from_results(results):
    """Keep the first rank for each set of query-node assignments."""
    rank_map = {}
    for index, result in enumerate(results or [], start=1):
        key = result_key(result)
        if key is not None and key not in rank_map:
            rank_map[key] = index
    return rank_map


def apply_weighted_rrf(data, ranker_results_by_source, weights, c_value):
    """
    Sort data["message"]["results"] in-place with weighted Reciprocal Rank Fusion.
    Args:
        data (dict): input data["message"]["results"] to be sorted in place
        ranker_results_by_source (dict): dict of already-ranked result lists from each ranker 
        source "infores:shepherd-aragorn" and "infores:shepherd-arax" with the list order reflecting that 
        ranker's ranking order.
        weights (dict): weights dict controlling each ranker's contribution for two rankers 
        "infores:shepherd-aragorn" and "infores:shepherd-arax"
        c_value (float): RRF dampening constant. Each matched result gets contribution of weight / (c_value + rank)

    Returns: a summary dict suitable for logging.
    """
    
    message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(message, dict):
        return {"applied": False, "reason": "missing_message"}

    results = message.get("results")
    if not results:
        return {"applied": False, "reason": "missing_results"}

    rank_maps = {}
    for source, source_results in ranker_results_by_source.items():
        source_key = str(source).strip().lower()
        if source_key in weights:
            rank_map = _rank_map_from_results(source_results)
            if rank_map:
                rank_maps[source_key] = rank_map

    if not rank_maps:
        return {"applied": False, "reason": "missing_ranker_results"}

    scored = []
    matched = 0
    for original_index, result in enumerate(results):
        key = result_key(result)
        score = 0.0
        source_ranks = {}
        source_contributions = {}
        if key is not None:
            for source, rank_map in rank_maps.items():
                rank = rank_map.get(key)
                if rank is None:
                    continue
                contribution = weights[source] / (c_value + rank)
                score += contribution
                source_ranks[source] = rank
                source_contributions[source] = contribution

        if source_ranks:
            matched += 1
        scored.append((score, original_index, result, source_ranks, source_contributions))

    if matched == 0:
        return {"applied": False, "reason": "no_matching_results"}

    scored.sort(key=lambda item: (-item[0], item[1]))

    previous_score = None
    previous_rank = None
    for rank, (score, _, result, source_ranks, source_contributions) in enumerate(scored, start=1):
        result["rrf_score"] = score
        result["rrf_ranker_ranks"] = source_ranks
        result["rrf_ranker_contributions"] = source_contributions

        if score != previous_score:
            previous_score = score
            previous_rank = rank
            result["rrf_rank"] = rank
        else:
            # tied score, hence tied rank
            result["rrf_rank"] = previous_rank

    message["results"] = [result for _, _, result, _, _ in scored]
    return {
        "applied": True,
        "ranker_sources": sorted(rank_maps.keys()),
        "matched_results": matched,
        "result_count": len(results),
        "c_value": c_value,
        "weights": {source: weights[source] for source in sorted(rank_maps.keys())},
    }
