from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional, Literal


class QueryGenerateRequest(BaseModel):
    prompt: str = Field(..., json_schema_extra={"example": "Show me the top 5 customers by revenue"})
    source: Literal["demo", "sandbox"] = "demo"


class QueryGenerateResponse(BaseModel):
    natural_language_query: str
    generated_sql: str
    columns: List[str]
    rows: List[Dict[str, Any]]
    execution_time_ms: int
    was_successful: bool = True
    truncated: bool = False
    explanation: Optional[str] = None
    error: Optional[str] = None
