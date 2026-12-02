"""Liquidmatics monitoring client — login token cache, search, type-routed diagnosis,
and result shaping (mirrors the live app)."""
import time
import threading
import httpx
from . import config

_lock = threading.Lock()
_token = None
_token_exp = 0.0
TTL = 50 * 60

ENDPOINT_BY_TYPE = {
    "DIA": "/diagnosis",
    "L3VPN": "/diagnosis/l3vpn",
    "IPT": "/diagnosis/ipt",
    "FTTH": "/diagnosis/ftth",
    "GPON": "/diagnosis/ftth",
}


def _login() -> str:
    global _token, _token_exp
    if not config.LIQUIDMATICS_EMAIL or not config.LIQUIDMATICS_PASSWORD:
        raise RuntimeError("Liquidmatics credentials not configured")
    r = httpx.post(f"{config.LIQUIDMATICS_BASE}/users/login",
                   json={"email": config.LIQUIDMATICS_EMAIL, "password": config.LIQUIDMATICS_PASSWORD},
                   timeout=20)
    r.raise_for_status()
    tok = (r.json() or {}).get("token")
    if not tok:
        raise RuntimeError("Login response missing token")
    _token = tok
    _token_exp = time.time() + TTL
    return tok


def _get_token() -> str:
    with _lock:
        if not _token or time.time() >= _token_exp:
            return _login()
        return _token


def _request_with_retry(method: str, path: str, *, params=None, body=None, timeout=20.0, retries=3):
    url = f"{config.LIQUIDMATICS_BASE}{path}"
    last_err = None
    for attempt in range(retries):
        tok = _get_token()
        try:
            r = httpx.request(
                method,
                url,
                params=params,
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=body,
                timeout=timeout,
            )
            if r.status_code == 401:
                with _lock:
                    _login()
                tok = _get_token()
                r = httpx.request(
                    method,
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                    timeout=timeout,
                )
            r.raise_for_status()
            return r.json()
        except (httpx.TransportError, ConnectionError, OSError) as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise
        except httpx.HTTPStatusError as e:
            last_err = e
            if e.response is not None and e.response.status_code >= 500 and attempt < retries - 1:
                time.sleep(0.4 * (attempt + 1))
                continue
            raise
    raise last_err


def _authed(method: str, path: str, body=None, timeout=240.0):
    return _request_with_retry(method, path, body=body, timeout=timeout, retries=3)


def search(query: str, limit: int = 10):
    if not query or not query.strip():
        return []
    data = _request_with_retry("GET", "/search", params={"q": query.strip(), "limit": limit}, timeout=20.0, retries=3)
    return data.get("results", []) if isinstance(data, dict) else []


def diagnose(interface_name=None, link_type=None, ip_address=None):
    norm = (link_type or "").upper()
    path = ENDPOINT_BY_TYPE.get(norm, "/diagnosis")
    if norm in ("FTTH", "GPON"):
        if not ip_address:
            raise ValueError("ipAddress required for FTTH/GPON")
        return _authed("POST", path, {"ip": ip_address})
    if not interface_name:
        raise ValueError("interfaceName required")
    return _authed("POST", path, {"interfaceName": interface_name})


def summarize_search_results(results):
    out = []
    for r in results or []:
        d = r.get("data") or {}
        is_ftth = r.get("type") in ("FTTH", "GPON")
        cap = d.get("capacity") if r.get("type") == "Shared" else None
        up = d.get("upmbps") if d.get("upmbps") is not None else cap
        down = d.get("downmbps") if d.get("downmbps") is not None else cap
        out.append({
            "customerName": r.get("customerName"),
            "cid": r.get("cid"),
            "interface": r.get("interface"),
            "status": r.get("status"),
            "type": r.get("type"),
            "switchName": r.get("switchName"),
            "neighborSwitch": None if is_ftth else (r.get("nbr") or d.get("nbr")),
            "port": d.get("port"),
            "upMbps": up,
            "downMbps": down,
            "area": (d.get("client_db") or {}).get("area"),
            "routeInstance": d.get("route_instance"),
            "ip": d.get("ip"),
            "pppoeUsername": (d.get("pppoeusername") or r.get("nbr")) if is_ftth else None,
        })
    return out


def summarize_diagnosis(diag: dict, capacity_mbps=None):
    ping = None
    if isinstance(diag.get("pingResults"), list) and diag["pingResults"]:
        ping = dict(diag["pingResults"][0])
    elif isinstance(diag.get("pingResult"), dict):
        ping = dict(diag["pingResult"])
    if ping and "ip" not in ping and diag.get("ip"):
        ping["ip"] = diag["ip"]

    gd = diag.get("graphData") or {}
    def series(samples):
        out = []
        for s in samples or []:
            try:
                out.append([int(s["clock"]) * 1000, round(float(s["value"]) / 1_000_000, 3)])
            except Exception:
                continue
        out.sort(key=lambda p: p[0])
        return out
    sent = series(gd.get("sentData"))
    recv = series(gd.get("recvData"))
    has_usage = bool(sent or recv)

    def peak(s): return max((p[1] for p in s), default=0.0)

    nb = diag.get("neighborSwitch")
    neighbor = nb if isinstance(nb, str) else ((nb or {}).get("name") or (nb or {}).get("ip")) if isinstance(nb, dict) else None

    summary = {
        "status_message": diag.get("message"),
        "ping": ping,
        "has_usage_data": has_usage,
        "switch_name": diag.get("switchName"),
        "neighbor_switch": neighbor,
        "route_instance": diag.get("routeInstance"),
        "customer_ip": diag.get("customerIp"),
        "customer_asn": diag.get("customerAsn"),
        "bgp_route_count": diag.get("bgpRouteCount") if isinstance(diag.get("bgpRouteCount"), int) else None,
        "bgp_routes": (diag.get("bgpRoutes") or [])[:5] if isinstance(diag.get("bgpRoutes"), list) else None,
        "media_type": diag.get("mediaType"),
        "customer_port": diag.get("customerPort"),
        "last_flapped": (diag.get("flappedInfo") or {}).get("lastFlapped"),
        "flap_ago": (diag.get("flappedInfo") or {}).get("durationAgo"),
    }
    if ping:
        try:
            maxl = float(ping.get("maxLatency", 0)); avgl = float(ping.get("avgLatency", 0)); std = float(ping.get("stddevLatency", 0))
            if maxl and avgl and (maxl > avgl * 4 or std > 10):
                summary["quality_warning"] = "High latency variance / jitter — may feel unstable for real-time apps."
        except Exception:
            pass
    fi = diag.get("flappedInfo")
    if isinstance(fi, dict) and fi.get("lastFlapped"):
        summary["flap_warning"] = f"Interface last flapped {fi.get('durationAgo', 'recently')} — connection may have had a brief drop."
    if has_usage:
        summary["sent_peak_mbps"] = peak(sent)
        summary["recv_peak_mbps"] = peak(recv)
        summary["capacity_mbps"] = capacity_mbps
        if capacity_mbps:
            summary["sent_peak_pct"] = round(100 * peak(sent) / capacity_mbps, 1)
            summary["recv_peak_pct"] = round(100 * peak(recv) / capacity_mbps, 1)
    else:
        summary["note"] = "No usage time-series — judge health from packet loss and latency."
    if ping and float(ping.get("packetLoss", 0)) >= 100 and has_usage:
        if max(peak(sent), peak(recv)) > 0.01:
            summary["icmp_filtered_likely"] = True
            summary["icmp_filtered_note"] = "100% ping loss but the link is passing traffic — firewall/router likely blocks inbound ICMP. The line itself is healthy."
    ei = diag.get("expiryInfo")
    if isinstance(ei, dict):
        summary["service_status"] = ei.get("status")
        summary["service_expiry_date"] = ei.get("topUpExpiry")
        summary["service_days_remaining"] = ei.get("daysRemaining") if isinstance(ei.get("daysRemaining"), int) else None
        summary["service_days_since_expiry"] = ei.get("daysSinceExpiry") if isinstance(ei.get("daysSinceExpiry"), int) else None
        summary["service_expiry_message"] = ei.get("message")
    ci = diag.get("customerInfo")
    if isinstance(ci, dict):
        summary["account_pppoe_username"] = ci.get("pppoeusername")

    chart = {"sent_mbps": sent, "recv_mbps": recv, "capacity_mbps": capacity_mbps}
    return summary, chart