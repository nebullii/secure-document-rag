"""One JSON log line per node. Never logs the question, chunk text, answer, or error message."""
import json, logging, time

from langgraph.errors import GraphBubbleUp

log = logging.getLogger("agent")
log.setLevel(logging.INFO)


def emit(level, **fields):
    log.log(level, json.dumps({"level": logging.getLevelName(level), **fields}))


def observed(name, node):
    """Wrap a node: log the result, and if it fails, log and raise again (fail closed)."""
    def run(state, runtime):
        start = time.perf_counter()
        base = {"msg": "node finished", "request_id": runtime.context.request_id,
                "node": name, "role": str(runtime.context.role)[:40]}

        def ms():
            return round((time.perf_counter() - start) * 1000)

        try:
            update = node(state, runtime)
        except GraphBubbleUp:              # a pause for human approval, not an error
            raise
        except PermissionError:
            emit(logging.WARNING, **base, outcome="denied", ms=ms())
            raise
        except Exception as e:
            emit(logging.ERROR, **base, outcome="error", error=type(e).__name__, ms=ms())
            raise
        fields = {}
        if "sql_chunks" in update:
            fields["sql_rows"] = len(update["sql_chunks"])        # a count, never row content
        if "chunks" in update:
            fields["chunk_ids"] = [c["chunk_id"] for c in update["chunks"]]
        for key in ("guard", "citations", "rewrite_check", "sql_check", "queries", "id_hits", "rerank_check", "unmask_check", "unmasked", "dropped_claims"):
            if key in update:
                fields[key] = update[key]
        if "usage" in update:
            fields.update(update["usage"])
        outcome = "refused" if name == "refuse" else "ok"
        if update.get("guard", "passed") != "passed":
            outcome = "blocked"
        emit(logging.INFO, **base, outcome=outcome, **fields, ms=ms())
        return update
    return run
