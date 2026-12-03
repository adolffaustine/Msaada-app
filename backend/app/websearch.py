"""Public web search adapter — disabled until WEB_SEARCH_API_KEY is set.
Providers: serper | brave | bing."""
import httpx
from . import config


def search(query: str, num: int = 5):
    q = (query or "").strip()
    if not q:
        return {"enabled": True, "results": [], "note": "Empty query."}
    if not config.WEB_SEARCH_API_KEY:
        return {"enabled": False, "results": [],
                "note": "Web search is not enabled yet. Answer from the knowledge base or offer to log a case."}
    try:
        p = config.WEB_SEARCH_PROVIDER
        if p == "serper":
            r = httpx.post("https://google.serper.dev/search",
                           headers={"X-API-KEY": config.WEB_SEARCH_API_KEY, "Content-Type": "application/json"},
                           json={"q": q, "num": num}, timeout=12)
            r.raise_for_status()
            data = r.json()
            results = [{"title": o.get("title"), "snippet": o.get("snippet"), "link": o.get("link")}
                       for o in (data.get("organic") or [])[:num]]
        elif p == "brave":
            r = httpx.get("https://api.search.brave.com/res/v1/web/search",
                          headers={"X-Subscription-Token": config.WEB_SEARCH_API_KEY, "Accept": "application/json"},
                          params={"q": q, "count": num}, timeout=12)
            r.raise_for_status()
            results = [{"title": o.get("title"), "snippet": o.get("description"), "link": o.get("url")}
                       for o in ((r.json().get("web") or {}).get("results") or [])[:num]]
        elif p == "bing":
            r = httpx.get("https://api.bing.microsoft.com/v7.0/search",
                          headers={"Ocp-Apim-Subscription-Key": config.WEB_SEARCH_API_KEY},
                          params={"q": q, "count": num}, timeout=12)
            r.raise_for_status()
            results = [{"title": o.get("name"), "snippet": o.get("snippet"), "link": o.get("url")}
                       for o in (((r.json().get("webPages") or {}).get("value")) or [])[:num]]
        else:
            return {"enabled": False, "results": [], "note": f"Unknown provider {p}."}
        return {"enabled": True, "provider": p, "query": q, "results": results}
    except Exception as e:
        return {"enabled": True, "results": [], "note": f"Web search failed: {e}"}