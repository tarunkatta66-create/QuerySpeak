import hashlib
import json
import re
from collections import OrderedDict
from typing import Optional, Tuple
from groq import Groq

from app.core.config import settings
from app.services.schema_service import get_formatted_schema_context
from app.services.sql_guard import check_sql


FEW_SHOT_EXAMPLES = """
Few-Shot Prompt Translation Examples:
-------------------------------------
User Prompt: "Top 5 customers by revenue"
Response: {"sql": "SELECT c.name, COUNT(o.id) AS total_orders, SUM(oi.quantity * p.price) AS total_revenue FROM customers c JOIN orders o ON c.id = o.customer_id JOIN order_items oi ON o.id = oi.order_id JOIN products p ON oi.product_id = p.id GROUP BY c.id, c.name ORDER BY total_revenue DESC LIMIT 5", "explanation": "Top 5 customers ranked by total revenue."}

User Prompt: "Products in Electronics"
Response: {"sql": "SELECT name, category, price FROM products WHERE category = 'Electronics'", "explanation": "Lists all products in the Electronics category."}
"""

_CACHE_MAX = 200
_QUERY_CACHE: OrderedDict[tuple[str, str, str], tuple[str, str]] = OrderedDict()


def _strip_fences(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


def _call_groq(client: Groq, messages: list[dict[str, str]], model: str = "openai/gpt-oss-120b") -> str:
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            max_tokens=512,
        )
        return (response.choices[0].message.content or "").strip()
    except Exception as exc:
        err_str = repr(exc).lower()
        if model != "openai/gpt-oss-20b" and ("429" in err_str or "model_not_found" in err_str or "rate_limit" in err_str):
            response = client.chat.completions.create(
                model="openai/gpt-oss-20b",
                messages=messages,
                temperature=0,
                max_tokens=512,
            )
            return (response.choices[0].message.content or "").strip()
        raise


def generate_sql_with_explanation(
    prompt: str,
    error_context: Optional[str] = None,
    schema_context_override: Optional[str] = None,
    source: str = "demo",
    mode: str = "demo",
    own_schema: Optional[str] = None,
) -> Tuple[str, str, str]:
    schema_context = schema_context_override if schema_context_override is not None else get_formatted_schema_context()
    schema_hash = hashlib.sha256(schema_context.encode("utf-8")).hexdigest()
    normalized_question = " ".join(prompt.strip().lower().split())
    cache_key = (source, normalized_question, schema_hash)

    if error_context is None and cache_key in _QUERY_CACHE:
        _QUERY_CACHE.move_to_end(cache_key)
        cached_sql, cached_exp = _QUERY_CACHE[cache_key]
        return prompt, cached_sql, cached_exp

    stmt_rule = (
        "- Single SQL statement only (SELECT, INSERT, UPDATE, DELETE, CREATE TABLE, ALTER TABLE, or DROP TABLE).\n"
        if mode == "sandbox"
        else "- Single SELECT statement only.\n"
    )
    system_prompt = (
        "You are a SQL generator. Rules:\n"
        "- PostgreSQL only.\n"
        f"{stmt_rule}"
        "- Use tables only from the provided schema.\n"
        "- Always use bare table names exactly as listed in the schema (for example: FROM customers). NEVER prefix a table with any schema or database name (no demo., no public., no queryspeak_demo_shop.).\n"
        "- No comments in SQL.\n"
        "- Text columns may contain free-form descriptions. When the question refers to a category or keyword that is not a column name, search for it inside the relevant text column using ILIKE '%keyword%' instead of returning NO_VALID_QUERY.\n"
        "- Output strict JSON only with keys \"sql\" and \"explanation\": "
        "{\"sql\": \"...\", \"explanation\": \"...\"}.\n"
        "- If the user's request cannot be answered with the given schema, output: "
        "{\"sql\": \"NO_VALID_QUERY\", \"explanation\": \"Cannot map request to schema.\"}\n\n"
        f"{schema_context}\n\n"
        f"{FEW_SHOT_EXAMPLES}"
    )

    user_content = f"User Request: {prompt}"
    if error_context:
        user_content += (
            f"\n\nThe previous SQL failed with this PostgreSQL error:\n{error_context}\n"
            "Fix the SQL and return strict JSON {\"sql\": \"...\", \"explanation\": \"...\"}."
        )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    try:
        client = Groq(api_key=settings.GROQ_API_KEY, timeout=25.0, max_retries=1)
        raw_output = _call_groq(client, messages)
    except Exception as exc:
        print(f"GROQ ERROR DETAIL: {repr(exc)}")
        raise ValueError("SQL generation service is temporarily unavailable. Please try again.") from exc

    parsed = None
    for attempt in range(2):
        try:
            parsed = json.loads(_strip_fences(raw_output))
            if isinstance(parsed, dict) and "sql" in parsed:
                break
            parsed = None
        except Exception:
            parsed = None
        if attempt == 0:
            try:
                retry_messages = messages + [
                    {"role": "assistant", "content": raw_output},
                    {"role": "user", "content": "Your output was not valid JSON. Return ONLY valid JSON: {\"sql\": \"...\", \"explanation\": \"...\"}."},
                ]
                raw_output = _call_groq(client, retry_messages)
            except Exception as exc:
                print(f"GROQ ERROR DETAIL: {repr(exc)}")
                raise ValueError("SQL generation service is temporarily unavailable. Please try again.") from exc

    if not parsed or not isinstance(parsed.get("sql"), str):
        raise ValueError("SQL generation service returned an invalid response. Please try again.")

    sql_text = parsed["sql"].strip()
    explanation = str(parsed.get("explanation") or "")

    if sql_text.upper() == "NO_VALID_QUERY":
        print(f"LLM UNMAPPED QUERY RAW OUTPUT: {raw_output}")
        tables = re.findall(r"^Table '([^']+)':", schema_context, re.MULTILINE)
        table_list = ", ".join(tables) if tables else "none"
        raise ValueError(
            f"I couldn't map that request to the available data "
            f"(tables: {table_list}). Try rephrasing."
        )

    guard = check_sql(sql_text, mode=mode, own_schema=own_schema)
    if not guard.ok:
        raise ValueError(f"Generated SQL failed safety validation: {guard.reason}")

    if error_context is None:
        _QUERY_CACHE[cache_key] = (guard.sql, explanation)
        if len(_QUERY_CACHE) > _CACHE_MAX:
            _QUERY_CACHE.popitem(last=False)

    return prompt, guard.sql, explanation


def generate_sql_query(prompt: str) -> Tuple[str, str]:
    nl_query, sql, _ = generate_sql_with_explanation(prompt)
    return nl_query, sql
