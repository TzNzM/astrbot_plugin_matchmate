"""A small editable bilingual alias table; matching never invokes an LLM."""

import re
import unicodedata

TEAM_ALIASES = {
    "manchesterunited": ["曼联", "曼彻斯特联", "manutd"],
    "manchestercity": ["曼城", "曼彻斯特城", "mancity"],
    "arsenal": ["阿森纳", "兵工厂"],
    "chelsea": ["切尔西"],
    "liverpool": ["利物浦"],
    "tottenhamhotspur": ["热刺", "托特纳姆热刺", "tottenham"],
    "newcastleunited": ["纽卡", "纽卡斯尔联", "newcastle"],
    "astonvilla": ["维拉", "阿斯顿维拉"],
    "barcelona": ["巴萨", "巴塞罗那"],
    "realmadrid": ["皇马", "皇家马德里"],
    "atleticomadrid": ["马竞", "马德里竞技"],
    "bayernmunich": ["拜仁", "拜仁慕尼黑", "bayernmunchen"],
    "borussiadortmund": ["多特", "多特蒙德", "dortmund"],
    "bayerleverkusen": ["勒沃库森", "药厂", "leverkusen"],
    "internazionale": ["国米", "国际米兰", "intermilan"],
    "acmilan": ["AC米兰", "米兰"],
    "juventus": ["尤文", "尤文图斯"],
    "napoli": ["那不勒斯"],
    "asroma": ["罗马", "roma"],
    "parissaintgermain": ["巴黎", "巴黎圣日耳曼", "psg"],
    "sportingcp": ["葡体", "葡萄牙体育", "里斯本竞技", "sportinglisbon"],
    "benfica": ["本菲卡"],
    "porto": ["波尔图"],
    "toluca": ["托卢卡", "托卢卡体育"],
    "atlas": ["阿特拉斯", "瓜达拉哈拉阿特拉斯"],
    "china": ["中国", "中国队", "国足", "China PR"],
    "fiji": ["斐济"],
    "morocco": ["摩洛哥"],
    "argentina": ["阿根廷"],
    "brazil": ["巴西"],
    "portugal": ["葡萄牙"],
    "england": ["英格兰"],
    "france": ["法国"],
    "germany": ["德国"],
    "spain": ["西班牙"],
    "sabahfk": ["沙巴巴库", "萨巴赫", "sabah"],
}


def normalize_team(name: str, custom: dict[str, list[str]] | None = None) -> str:
    value = unicodedata.normalize("NFKD", name).lower()
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = re.sub(r"[\W_]", "", value)
    if value in {"国少", "国少队", "中国17"}:
        value = "中国u17"
    age_match = re.search(r"(?:under|u)(\d{2})(?!\d)", value)
    age = "u" + age_match[1] if age_match else ""
    base = value[: age_match.start()] + value[age_match.end() :] if age_match else value
    for canonical, aliases in {**TEAM_ALIASES, **(custom or {})}.items():
        for alias in [canonical, *aliases]:
            normalized = re.sub(r"[\W_]", "", alias.lower())
            if value == normalized:
                return canonical
            if age and base == normalized:
                return canonical + age
    return value


def matches_query(home: str, away: str, query: str, custom=None) -> bool:
    query = re.sub(r"(?<!\d)(17|19|20|21|23)(?:岁)?比赛", r"U\1", query)
    terms = [term for term in re.split(r"\s+|对阵|对|vs\.?|VS|[：:]", query.strip()) if term]
    teams = (normalize_team(home, custom), normalize_team(away, custom))
    return all(any(normalize_team(term, custom) in team for team in teams) for term in terms)
