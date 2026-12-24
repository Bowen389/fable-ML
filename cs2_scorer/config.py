"""Transparent configuration and constants for CS2 Daily Scoring System v1."""

VERSION = "daily-score-v3-google"
EDITION = "谷歌开发版"

# Liquidity & universe filters (applied strictly point-in-time)
MIN_HISTORY_DAYS = 45       # Allows 2025-11+ coverage while supporting MA30/MACD/ATR14
MAX_FLAT_RATIO = 0.25       # Cumulative high==low ratio cap in causal cleaning
MAX_SAME_RATIO = 0.35       # Cumulative close==prev_close ratio cap in causal cleaning
MAX_RECENT_FLAT_14 = 0.35   # Recent 14-day illiquidity filter
MIN_PRICE = 20.0            # Exclude ultra-low-price items with huge bid-ask spread

# Cost assumptions for validation
FEE_YOUPIN = 0.01           # 1.0% selling fee (YOUPIN / Buff reference)
FEE_CONSERVATIVE = 0.025    # 2.5% fee
SLIPPAGE_ONE_WAY = 0.005    # 0.5% one-way slippage (~3.5% roundtrip total)


def net_return_1pct(gross):
    return (1.0 + gross) * (1.0 - FEE_YOUPIN) - 1.0


def net_return_conservative(gross):
    return (1.0 + gross) * (1.0 - SLIPPAGE_ONE_WAY) / (1.0 + SLIPPAGE_ONE_WAY) * (1.0 - FEE_CONSERVATIVE) - 1.0


# Market regime thresholds (strictly causal)
OVERHEAT_MA30_DEV = 0.095   # Equal-weight index > +9.5% above MA30 -> overheat warning
OVERHEAT_R14 = 0.14         # Equal-weight index 14d return >= +14% -> overheat warning
BULL_ABOVE_MA30 = 0.50      # >= 50% items above MA30
REPAIR_ABOVE_MA30 = 0.35    # >= 35% items above MA30 for early repair try

REGIME_META = {
    "BULL_RIGHT": {
        "cn": "健康右侧多头",
        "gate": "OPEN",
        "position_hint": "60%–80%（顺势右侧，优先低乖离回踩与主线放量）",
        "allow_new_entry": True,
    },
    "REPAIR_TRY": {
        "cn": "止跌修复试探",
        "gate": "CAUTIOUS",
        "position_hint": "20%–40%（左侧转右侧试探，严格不追高）",
        "allow_new_entry": True,
    },
    "OVERHEAT": {
        "cn": "短线过热（禁追高）",
        "gate": "PULLBACK_ONLY",
        "position_hint": "≤30% 底仓观察（多头格局但乖离偏高，仅限未超上限标的或等回踩）",
        "allow_new_entry": True,
    },
    "BEAR_DEFENSE": {
        "cn": "熊市防御（关闭买点）",
        "gate": "CLOSED",
        "position_hint": "0% 新开仓（空头压制，仅输出评分供防御观察）",
        "allow_new_entry": False,
    },
    "UNKNOWN": {
        "cn": "数据不足",
        "gate": "CLOSED",
        "position_hint": "0%（样本不足，暂不开仓）",
        "allow_new_entry": False,
    },
}

# Regime-adaptive pillar weights (sum = 100 before penalty)
WEIGHTS_UP = {
    "trend": 32.0,      # 中期趋势与14日动量（避开7日冷却噪声，纳入MA30/MA90）
    "sector": 18.0,     # 武器/手套板块14日共振
    "position": 25.0,   # 位置与7日冷却期反追高安全度
    "volatility": 15.0, # 波动收敛与风控质量
    "pattern": 10.0,    # 传统四类买点确认（仅非追高状态生效）
}

WEIGHTS_DEFENSE = {
    "trend": 18.0,
    "sector": 12.0,
    "position": 32.0,
    "volatility": 32.0,
    "pattern": 6.0,
}

# Anti-chasing filter for traditional pattern confirmation
PAT_MAX_UP7 = 0.12
PAT_MAX_MA7_DEV = 0.06
PAT_MAX_UPPER_SHADOW = 0.03

# Core High-Liquidity Pool for Track B (Core Leader Momentum & Consolidation Score)
CORE_FAMILIES = {
    "AK-47", "M4A4", "M4A1-S", "AWP", "USP-S", "Glock-18", "Desert Eagle",
    "Galil AR", "FAMAS", "Five-SeveN", "SSG 08", "MP9", "MAC-10",
}
CORE_MIN_PRICE = 50.0
CORE_MAX_FLAT_14 = 0.15

# Track B (Core Leader) pillar weights (sum = 100 before blow-off penalty)
LEADER_WEIGHTS = {
    "trend": 35.0,      # 中长期龙头趋势 (r_14, ma7_30, ma14_60, ma30_90, ma60_slope5)
    "sector": 15.0,     # 板块14日共振
    "cooling": 28.0,    # 3日短线冷却与波动收敛（避开3日尖顶追高，抓强势蓄势）
    "elasticity": 10.0, # 适度高弹性甜点区 (ATR 4%-8.5%)
    "pattern": 12.0,    # 传统四类买点点火确认（r_3<=12% 即可生效，不再误杀底部起爆）
}

# Grade cutoffs (0-100 score)
GRADE_THRESHOLDS = [
    (75.0, "S"),
    (65.0, "A"),
    (55.0, "B"),
    (45.0, "C"),
    (0.0, "D"),
]

# Track W (>=200 RMB Wave-Ignition Dual Radar: Day -1 Pre-Ignition & Day 0 Breakout Day-1)
WAVE_MIN_PRICE = 200.0
WAVE_MAX_FLAT_14 = 0.10
WAVE_CLIMAX_UP4_FRAC = 0.35   # >=35% of >=200 pool surging >=4% in 1 day -> broad euphoria climax
WAVE_CLIMAX_MKT_R3 = 0.08     # >=200 pool 3d median >= +8% -> short-term overheated
WAVE_IGN_MAX_R1 = 0.30        # >30% single-day spike excluded as sudden event/news jump (e.g. Armory news)
WAVE_NEWS_SPIKE_CAP = 0.40    # Exclude items with >40% single-day event gap in trailing 14d (Armory filter)
