"""Mock usage warehouse (stands in for a SQL warehouse such as Snowflake).

Like a warehouse's SQL-over-HTTP API, it takes a statement with bind parameters
and returns columns and rows. The connection is read-only.
"""

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from mocks.state import MockState, get_state

router = APIRouter(tags=["usage warehouse"])


class Query(BaseModel):
    sql: str = Field(min_length=1)
    params: list[str | int | float | None] = []


@router.post("/queries")
def run_query(query: Query, state: MockState = Depends(get_state)) -> dict:
    with state.lock:
        try:
            cursor = state.fixtures.usage_db.execute(query.sql, query.params)
            rows = cursor.fetchall()
        except sqlite3.Error as error:
            raise HTTPException(status_code=400, detail=f"query failed: {error}") from error
    columns = [column[0] for column in cursor.description or []]
    return {"columns": columns, "rows": [list(row) for row in rows]}
