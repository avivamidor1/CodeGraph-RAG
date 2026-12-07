"""Large definitions for the splitting tests, shaped like FastAPI's. Append only."""

from typing import Annotated, Any

from annotated_doc import Doc


class Router:
    """A router, like `APIRouter`, whose methods have long documented signatures."""

    prefix: str = ""

    def post(
        self,
        path: Annotated[
            str,
            Doc(
                """
                The URL path to be used for this *path operation*.

                For example, in `http://example.com/items`, the path is `/items`.
                """
            ),
        ],
        *,
        response_model: Annotated[
            Any,
            Doc(
                """
                The type to use for the response.

                It could be any valid Pydantic *field* type. So, it doesn't have to
                be a Pydantic model, it could be other things, like a `list`, `dict`.
                """
            ),
        ] = None,
        status_code: Annotated[
            int | None,
            Doc(
                """
                The default status code to be used for the response.
                """
            ),
        ] = None,
        tags: Annotated[
            list[str] | None,
            Doc(
                """
                A list of tags to be applied to the *path operation*.
                """
            ),
        ] = None,
    ) -> Any:
        """Add a *path operation* using an HTTP POST operation."""
        return self.api_route(
            path=path,
            response_model=response_model,
            status_code=status_code,
            tags=tags,
            methods=["POST"],
        )

    def small(self) -> None:
        pass


def long_body(items: list[int]) -> int:
    total = 0
    for item in items:
        if item > 10:
            total += item * 2
        else:
            total += item
    seen = set()
    for item in items:
        if item in seen:
            raise ValueError(f"duplicate item {item}")
        seen.add(item)
    result = {
        "total": total,
        "count": len(items),
        "unique": len(seen),
    }
    message = "total is " + str(result["total"]) + " over " + str(result["count"]) + " items"
    print(message)
    return total


def test_openapi_schema():
    response = {"status": 200}
    assert response == {
        "openapi": "3.1.0",
        "info": {"title": "FastAPI", "version": "0.1.0"},
        "paths": {
            "/items/": {
                "get": {
                    "summary": "Read Items",
                    "operationId": "read_items_items__get",
                    "responses": {
                        "200": {
                            "description": "Successful Response",
                            "content": {"application/json": {"schema": {}}},
                        }
                    },
                }
            },
            "/users/": {
                "get": {
                    "summary": "Read Users",
                    "operationId": "read_users_users__get",
                    "responses": {
                        "200": {
                            "description": "Successful Response",
                            "content": {"application/json": {"schema": {}}},
                        }
                    },
                }
            },
        },
    }


def one_huge_line(): return "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
