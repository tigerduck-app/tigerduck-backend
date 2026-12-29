"""The departments the Student page shows beside a student id."""

from __future__ import annotations

import re

# The department code in a student id, as the apps read it (`NTUSTDepartment` in tigerduck-app),
# with the name the app-translation strings give it.
DEPARTMENTS = {
    "01": "工業管理系",
    "02": "電子工程系",
    "03": "機械工程系",
    "04": "材料科學與工程系",
    "05": "營建工程系",
    "06": "化學工程系",
    "07": "電機工程系",
    "08": "企業管理系",
    "09": "資訊管理系",
    "10": "設計系",
    "11": "數位學習與教育研究所",
    "12": "自動化及控制研究所",
    "13": "建築系",
    "15": "資訊工程系",
    "16": "管理研究所",
    "17": "應用外語系",
    "18": "財務金融研究所",
    "19": "光電工程研究所",
    "20": "科技管理研究所",
    "21": "管理學院 MBA",
    "22": "應用科技研究所",
    "23": "醫學工程研究所",
    "24": "專利研究所",
    "25": "色彩與照明科技研究所",
    "27": "資通科技國際學士學位學程",
    "30": "不分系學士班",
    "31": "工程學士班",
    "32": "電資學士班",
    "33": "管理學士班",
    "37": "全球發展工程學士學位學程",
    "51": "智慧製造科技研究所",
    "52": "人工智慧跨域科技研究所",
    "53": "能源永續科技研究所",
    "54": "先進半導體科技研究所",
}
_STUDENT_ID = re.compile(r"[BMD][0-9]{3}([0-9]{2})[0-9]{3}")


def shown_departments(student_id: str | None, stored: list) -> list[dict]:
    """The stored `user_departments` rows, the major first. A student whose app sent no major gets the
    one their student id names, marked `guessed`."""
    shown = [{"kind": r["kind"], "name": r["name"], "guessed": False} for r in stored]
    if not any(d["kind"] == "major" for d in shown):
        match = _STUDENT_ID.fullmatch(student_id or "")
        name = DEPARTMENTS.get(match[1]) if match else None
        if name:
            shown.append({"kind": "major", "name": name, "guessed": True})
    return sorted(shown, key=lambda d: ("major", "double_major", "minor").index(d["kind"]))
