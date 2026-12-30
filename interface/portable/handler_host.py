"""Intel Mac transport for the shared in-memory handlers, with no FastMCP dependency."""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tweval import contract
from tweval.mock.core import ContractTool
from tweval.mock.registry import EpisodeStore, discover_handlers


def create_mock_app():
    store = EpisodeStore()
    handlers = discover_handlers()
    listings = {s.key: contract.served_tools(s.key) for s in contract.servers()}
    specs = {(k, t["name"]): t for k, tools in listings.items() for t in tools}

    async def mcp(request):
        service = request.path_params["service"]
        if service not in listings:
            return Response(status_code=404)
        body = await request.json()
        method = body.get("method")
        if method == "initialize":
            result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": service, "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": listings[service]}
        elif method == "tools/call":
            token = request.headers.get("authorization", "")
            world = store.get(token[7:]) if token.startswith("Bearer ") else None
            if world is None:
                return Response(status_code=403)
            params = body["params"]
            name = params["name"]
            spec = specs.get((service, name))
            if spec is None:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "error": {"code": -32602, "message": "Unknown tool"},
                    }
                )
            tool = ContractTool(service, spec, handlers[service].get(name), world)
            result = await tool.run(params.get("arguments", {}))
        else:
            result = {}
        return JSONResponse({"jsonrpc": "2.0", "id": body["id"], "result": result})

    return Starlette(routes=[Route("/{service}/mcp", mcp, methods=["POST"])]), store
