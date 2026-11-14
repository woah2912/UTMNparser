# utmn_parser/diagnose.py
"""Диагностика источников: проверка robots.txt, AI-opt-out и доступности."""
import logging
from .config import Config
from .http import Fetcher, FetchError, AntiBotDetected
from .pipeline import Shared

log = logging.getLogger("utmn.diagnose")

def diagnose_all(cfg: Config):
    shared = Shared(cfg)
    agents = cfg.robots.get("ai_optout_agents", [])
    print(f"{'Источник':<15} {'robots':<10} {'allowed':<10} {'AI-optout':<30} {'Доступность'}")
    print("-" * 90)
    for sid, s in cfg.sources.items():
        base = s["base_url"]
        e = shared.robots.entry(base)
        allowed = shared.robots.allowed(base)
        optout = shared.robots.ai_optout(base, agents)
        home = "—"
        if allowed and not optout:
            f = Fetcher(cfg.http, shared.limiter, shared.robots, cfg.antibot)
            try:
                p = f.get(base)
                home = f"HTTP {p.status}, {len(p.content)//1024} КБ"
            except AntiBotDetected as ex:
                home = f"АНТИБОТ: {ex.reason}"
            except FetchError as ex:
                home = f"ОШИБКА: {ex.reason} {ex.status or ''}"
            finally:
                f.close()
        elif optout:
            home = "пропущен (AI-optout)"
        print(f"{sid:<15} {e.mode:<10} {str(allowed):<10} {','.join(optout) or '—':<30} {home}")

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    diagnose_all(Config())