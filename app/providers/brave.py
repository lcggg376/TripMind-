"""Brave Web Search transport shared by the scoped travel searches."""
import httpx


async def search_web_rows(query: str, api_key: str, count: int = 10) -> list[dict]:
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            params={"q": query, "count": count},
        )
        response.raise_for_status()
        return response.json().get("web", {}).get("results") or []
