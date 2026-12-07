"""RAG agent graph: rewrite -> sql (transaction IDs) -> retrieve (exact-ID route + multi-query hybrid + rerank) -> generate -> judge -> unmask; refuse when anything fails a check."""
import os
import sys
import uuid
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

import generate as gen
import judge as jd
from observe import observed
from retrieve import make_clients, retrieve_routed
import rerank as rr
import rewrite as rw
import sql_tool as sql
import unmask as um

TOP_K = 5                                 # chunks the LLM sees
REFUSAL = "I could not find this in the documents you can access."

class State(TypedDict, total=False):      # data that changes, shared by the nodes
    question: str
    query: str            # what we search with; the LLM still sees the question
    rewrite_check: str    # 'passed' or why the original question was used
    sql_chunks: list[dict]  # transaction rows, as sources
    sql_check: str        # 'passed', 'no_ids', 'not_allowed', 'no_db' or the error type
    queries: int          # how many distinct queries were searched (1 or 2)
    id_hits: int          # chunks that came from a doc ID named in the question
    rerank_check: str     # 'passed', 'no_reranker', 'nothing_to_rerank' or the error type
    chunks: list[dict]
    answer: str
    claims: list[dict]    # checked claims, for the judge (never logged)
    dropped_claims: int   # claims the judge removed as unsupported
    citations: list[int]
    guard: str            # 'passed' or why the answer was blocked (quote_not_found, unsupported_claim, ...)
    usage: dict           # token counts, for cost
    unmask_check: str     # 'passed', 'no_tokens', 'not_allowed' (refused), 'too_many', 'no_vault' or the error type
    unmasked: dict        # token type -> count swapped for real values (never the values)

@dataclass(frozen=True)                   # fixed for this run; the LLM cannot change it
class Context:
    role: str
    search: Any
    bedrock: Any
    request_id: str
    db: Any = None        # read-only Postgres connection, or None when there is no database
    reranker: Any = None  # cross-encoder, or None: then the search order is used
    vault: Any = None     # VaultReader, or None: answers keep their tokens


def rewrite_node(state: State, runtime: Runtime[Context]):
    """Optional helper: any failure falls back to the original question (search still works)."""
    question = state["question"]
    try:
        query, usage = rw.rewrite(runtime.context.bedrock, question)
    except ValueError:
        return {"query": question, "rewrite_check": "bad_schema"}
    except Exception as e:                # model down or throttled: degrade, never fail the request
        return {"query": question, "rewrite_check": f"model_error:{type(e).__name__}"}
    reason = rw.check(question, query)
    return {"query": query if reason == "passed" else question, "rewrite_check": reason, "usage": usage}


def sql_node(state: State, runtime: Runtime[Context]):
    """Exact transaction lookup. Any failure degrades to 'no rows': retrieval still runs,
    and generate refuses if nothing answers the question. It never invents a row."""
    c = runtime.context
    if not sql.find_txn_ids(state["question"]):
        return {"sql_chunks": [], "sql_check": "no_ids"}
    if c.db is None:
        return {"sql_chunks": [], "sql_check": "no_db"}
    try:
        rows, check = sql.lookup(c.db, state["question"], c.role)
    except Exception as e:                # timeout, DB down, bad ID: log the type, not the message
        return {"sql_chunks": [], "sql_check": f"db_error:{type(e).__name__}"}
    return {"sql_chunks": rows, "sql_check": check}


def retrieve_node(state: State, runtime: Runtime[Context]):
    c = runtime.context
    # Search with the original AND the rewrite; same text twice is searched once
    queries = list(dict.fromkeys([state["question"], state.get("query", state["question"])]))
    found = state.get("sql_chunks", []) + retrieve_routed(c.search, c.bedrock, queries, c.role, k=rr.CANDIDATES)
    if c.reranker is None:
        chunks, check = found[:TOP_K], "no_reranker"
    else:                                 # re-score with the cleaned query; failure keeps search order
        chunks, check = rr.rerank(c.reranker, queries[-1], found, k=TOP_K)
    return {"chunks": chunks, "queries": len(queries), "rerank_check": check,
            "id_hits": sum(ch.get("route") == "id" for ch in chunks)}


def after_retrieve(state: State):         # conditional edge: picks the next node
    return "generate" if state["chunks"] else "refuse"


def generate_node(state: State, runtime: Runtime[Context]):
    try:
        out, usage = gen.generate(runtime.context.bedrock, state["question"], state["chunks"])
    except ValueError:                    # broken output never reaches the user
        return {"guard": "bad_schema", "citations": []}
    guard = gen.check(out, state["chunks"], state["question"])   # quotes and numbers checked in code, not trusted
    update = {"guard": guard, "citations": gen.citations(out), "usage": usage}
    if guard == "passed":
        update["answer"] = gen.answer_text(out)   # built only from checked claims
        update["claims"] = gen.checked_claims(out)
    return update


def after_generate(state: State):
    return "judge" if state["guard"] == "passed" else "refuse"


def judge_node(state: State, runtime: Runtime[Context]):
    """Second model checks each claim against its source. Unsupported claims are dropped;
    the answer is rebuilt from the rest. Nothing left, or the judge fails: refuse (fail closed)."""
    claims = state["claims"]
    try:
        kept, usage = jd.judge(runtime.context.bedrock, claims, state["chunks"])
    except ValueError:
        return {"guard": "judge_bad_schema"}
    except Exception as e:                # judge down: we cannot vouch for the answer, so refuse
        return {"guard": f"judge_error:{type(e).__name__}"}
    used = state.get("usage", {})
    update = {"usage": {k: used.get(k, 0) + usage[k] for k in usage},
              "dropped_claims": len(claims) - len(kept)}
    if not kept:
        return {**update, "guard": "unsupported_claim"}
    return {**update, "guard": "passed", "claims": kept,
            "answer": " ".join(c["text"].strip() for c in kept),
            "citations": sorted({c["source"] for c in kept})}


def after_judge(state: State):
    return "unmask" if state["guard"] == "passed" else "refuse"


def unmask_node(state: State, runtime: Runtime[Context]):
    """Runs only on a checked answer. Swaps tokens for real values if the role may see them."""
    c = runtime.context
    text, check, counts = um.unmask(c.vault, state["answer"], c.role)
    return {"answer": text, "unmask_check": check, "unmasked": counts}


def after_unmask(state: State):           # a value this role may not see: refuse, do not hint it exists
    return "refuse" if state["unmask_check"] == "not_allowed" else END


def refuse_node(state: State, runtime: Runtime[Context]):
    return {"answer": REFUSAL}


def build_graph():
    g = StateGraph(State, context_schema=Context)
    g.add_node("rewrite", observed("rewrite", rewrite_node))
    g.add_node("sql", observed("sql", sql_node))
    g.add_node("retrieve", observed("retrieve", retrieve_node))
    g.add_node("generate", observed("generate", generate_node))
    g.add_node("judge", observed("judge", judge_node))
    g.add_node("unmask", observed("unmask", unmask_node))
    g.add_node("refuse", observed("refuse", refuse_node))
    g.add_edge(START, "rewrite")
    g.add_edge("rewrite", "sql")
    g.add_edge("sql", "retrieve")
    g.add_conditional_edges("retrieve", after_retrieve, ["generate", "refuse"])
    g.add_conditional_edges("generate", after_generate, ["judge", "refuse"])
    g.add_conditional_edges("judge", after_judge, ["unmask", "refuse"])
    g.add_conditional_edges("unmask", after_unmask, ["refuse", END])
    g.add_edge("refuse", END)
    return g.compile()


if __name__ == "__main__":
    question, role = sys.argv[1], sys.argv[2]
    search, bedrock = make_clients()
    db = sql.connect() if os.environ.get("AGENT_DB_URL") else None
    import boto3
    vault = um.VaultReader(boto3.client("kms", region_name="us-east-2"),
                           boto3.client("dynamodb", region_name="us-east-2"))
    result = build_graph().invoke({"question": question},
                                  context=Context(role, search, bedrock, str(uuid.uuid4()), db, rr.CrossEncoder(), vault))
    print(result.get("answer", ""))
    print("guard:", result.get("guard"), "| citations:", result.get("citations"),
          "| unmask:", result.get("unmask_check"), result.get("unmasked"))
    for c in result["chunks"]:
        print(c.get("route") or round(c.get("rerank_score", c["score"]), 4), c["doc_id"], "p", c["page"], "|", c["text"][:90])
