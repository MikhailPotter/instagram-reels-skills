"""Render the dated statistics and evidence of a published profile review."""
from catalog import METRICS

RUSSIAN_LABELS = {
    "reel": "Reels", "post": "Посты", "carousel": "Карусели", "lifetime": "За всё время",
    "views": "Просмотры", "likes": "Отметки «Нравится»", "comments": "Комментарии", "saves": "Сохранения",
    "shares": "Действия «Поделиться»", "plays": "Воспроизведения", "reposts": "Репосты",
    "sends": "Отправки", "reach": "Охват", "watch_time_seconds": "Время просмотра (с)",
    "average_watch_time_seconds": "Среднее время просмотра (с)",
    "Publication": "Публикация", "Published (UTC)": "Дата публикации (UTC)",
    "Age at cutoff (days)": "Возраст на дату отчёта (дни)", "Metric": "Метрика", "Median": "Медиана",
    "Known / found": "Есть данные / найдено", "Value": "Значение", "Observed": "Дата замера",
    "Age at measurement (days)": "Возраст на дату замера (дни)", "Source": "Источник", "Window": "Период",
}


def source_cell(source):
    return " ".join(source.splitlines()).replace("\\", "\\\\").replace("|", "\\|")


def undated_note(codes, language):
    names = ", ".join(codes)
    if language == "ru":
        return f"Дата публикации неизвестна у {names}. В подсчёты и выборку вошли публикации с подтверждённой датой."
    return f"Publication date unavailable for {names}. Counts and samples use publications with confirmed dates."


def table(stats, language="en"):
    russian = language == "ru"

    def label(value):
        return RUSSIAN_LABELS.get(value, value) if russian else value

    def heading(*columns):
        return [" | ".join(label(c) for c in columns), " | ".join("---" for _ in columns)]

    window = label(stats["window"])
    lines = [f"# @{stats['profile']} · {stats['start']} – {stats['end']} (UTC)", "",
             (f"Учтены замеры по {stats['as_of']}. Период измерения публикаций — {window}." if russian else
              f"Observed by {stats['as_of']}. Publication measurement window: {window}."),
             "Прочерк означает, что данных нет." if russian else "A dash means unavailable.", ""]
    if stats["undated"]:
        lines += [undated_note(stats["undated"], language), ""]
    for kind, group in stats["groups"].items():
        if russian:
            title = f"{label(kind)} (найдено {group['found']})"
            coverage = "Охват публикаций за период полный." if group["complete"] else "Охват публикаций за период частичный."
            rate = "Публикаций в неделю"
        else:
            title = f"{kind} ({group['found']} found)"
            coverage = "Coverage: complete." if group["complete"] else "Coverage: partial."
            rate = "Publications per week"
        if group["complete"]:
            coverage += f" {rate}: {group['per_week']:.2f}."
        lines += [f"## {title}", "", coverage, ""]
        keys = [k for k in METRICS if k in METRICS[:5] or group["metrics"][k]["known"]]
        lines.extend(heading("Publication", "Published (UTC)", "Age at cutoff (days)", *keys))
        readings = []
        for publication in stats["publications"]:
            if publication["format"] != kind:
                continue
            code = publication["code"]
            url = f"https://www.instagram.com/{'reel' if kind == 'reel' else 'p'}/{code}/"
            values = [str(publication["metrics"].get(key, {}).get("value", "—")) for key in keys]
            lines.append(" | ".join([f"[{code}]({url})", publication["published"], str(publication["age_days"]), *values]))
            for key, reading in publication["metrics"].items():
                readings.append(f"{code} | {label(key)} | {reading['value']} | {reading['at']} | "
                                f"{reading['age_days']} | {source_cell(reading['source'])}")
        lines += ["", *heading("Metric", "Median", "Known / found")]
        for key in keys:
            metric = group["metrics"][key]
            value = metric["median"] if metric["known"] else "—"
            lines.append(f"{label(key)} | {value} | {metric['known']} / {metric['total']}")
        if readings:
            lines += ["", *heading("Publication", "Metric", "Value", "Observed", "Age at measurement (days)", "Source"),
                      *readings]
        lines.append("")
    if stats.get("account_observations"):
        lines += ["## Статистика аккаунта" if russian else "## Account Insights", "",
                  *heading("Metric", "Value", "Window", "Observed", "Source")]
        for obs in stats["account_observations"]:
            for key, value in obs["values"].items():
                lines.append(f"{label(key)} | {value} | {label(obs['window'])} | {obs['at']} | {source_cell(obs['source'])}")
    return "\n".join(lines)
