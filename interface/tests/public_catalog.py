"""Opt-in, unsigned discovery. This module is never run by test discovery."""

import argparse
import asyncio
import json

import httpx

from tweval import contract
from workbench.google import URLS, Google, exposed
from workbench.oauth import SCOPES


class CatalogOnly:
    """Model the broadest local selection. There is no credential or account."""

    services = {key: list(options)[-1] for key, options in SCOPES.items()}


async def guard(request):
    if (
        request.method != "POST"
        or str(request.url) not in URLS.values()
        or "authorization" in request.headers
        or "cookie" in request.headers
        or request.headers.get("Mcp-Method") != "tools/list"
        or json.loads(request.content)["method"] != "tools/list"
    ):
        raise RuntimeError("Only public tools/list is permitted.")


async def reject(_):
    raise RuntimeError("No tool calls or approvals in a catalog check.")


async def check():
    counts = {}

    async def record(event):
        counts[event["service"]] = event

    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=15, event_hooks={"request": [guard]}
    ) as client:
        gateway = Google(client, CatalogOnly(), reject, record)
        for key in URLS:
            tools = await gateway.discover(key)
            reference = {t["name"]: t for t in contract.served_tools(key)}
            counts[key]["capture"] = len(reference)
            counts[key]["read"] = sum(exposed(key, "read", reference[t["name"]], t) for t in tools)
    fields = ["capture", "listed", "differences", "trimIssues", "read", "available"]
    print("service", *fields, sep="\t")
    for key, row in counts.items():
        print(key, *(row[f] for f in fields), sep="\t")
    print("total", *(sum(r[f] for r in counts.values()) for f in fields), sep="\t")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-listings", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(check())
