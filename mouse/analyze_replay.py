"""Summarize mouse deaths and observed enemy movement from a recorded run.

Usage: python analyze_replay.py [data/run-....jsonl.gz]
The report uses only observations. A move reason such as "dead" or "spawn"
does not identify the source of HP damage by itself.
"""

from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path


HERE = Path(__file__).resolve().parent


def point(value):
    if isinstance(value, list) and len(value) >= 2:
        return value[0], value[1]
    return None


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def analyze(path):
    rounds = set()
    frames = 0
    previous = None
    enemies_seen = 0
    enemy_moves = Counter()
    previous_enemy = {}
    deaths = []
    seen_deaths = set()
    try:
        with gzip.open(path, "rt", encoding="utf-8") as source:
            for line in source:
                try:
                    arena = json.loads(line).get("arena") or {}
                except ValueError:
                    continue
                round_id, turn = arena.get("roundId"), arena.get("turnNo")
                if round_id is None or turn is None:
                    continue
                frames += 1
                rounds.add(round_id)
                own = {m.get("id"): m for m in arena.get("mice") or []}
                enemy = arena.get("enemy") or []
                for mouse in enemy:
                    pos = point(mouse.get("position"))
                    if not pos or not mouse.get("id"):
                        continue
                    enemies_seen += 1
                    key = round_id, mouse["id"]
                    old = previous_enemy.get(key)
                    if old and old[0] == turn - 1:
                        enemy_moves[distance(old[1], pos)] += 1
                    previous_enemy[key] = (turn, pos)
                for move in arena.get("moves") or []:
                    if move.get("alive") is not False:
                        continue
                    key = round_id, turn, move.get("mouseId")
                    if key in seen_deaths:
                        continue
                    seen_deaths.add(key)
                    old = (previous[2].get(move.get("mouseId"))
                           if previous and previous[0] == round_id and previous[1] == turn - 1 else None)
                    death_pos = point(move.get("position"))
                    close_enemy = [m.get("id", "")[:8] for m in enemy
                                   if death_pos and point(m.get("position"))
                                   and distance(death_pos, point(m["position"])) <= 12]
                    trap_event = any(death_pos and point(event.get("position")) == death_pos
                                     for event in arena.get("trapEvents") or [])
                    deaths.append({"round": round_id, "turn": turn,
                                   "mouse": str(move.get("mouseId") or "")[:8],
                                   "moveReason": move.get("reason") or "—",
                                   "lastHp": old.get("hp") if old else None,
                                   "lostCoins": (old.get("pocket") or {}).get("coins") if old else None,
                                   "position": death_pos, "nearbyEnemies": close_enemy,
                                   "trapEventHere": trap_event})
                previous = round_id, turn, own
    except EOFError:
        # A live writer may not have finished its final compressed block.
        pass
    return {"frames": frames, "rounds": len(rounds), "deaths": deaths,
            "enemiesSeen": enemies_seen, "enemyMoves": dict(enemy_moves)}


def markdown(report, filename):
    deaths = report["deaths"]
    reasons = Counter(d["moveReason"] for d in deaths)
    lines = [f"# Анализ смертей: {filename}", "",
             f"Кадров: {report['frames']}; раундов: {report['rounds']}; "
             f"событий гибели: {len(deaths)}.", "",
             "`moveReason` описывает выполнение команды, а не всегда причину потери HP. "
             "При отсутствии события ловушки источник смерти остаётся неподтверждённым.", "",
             "Причины остановки движения у погибших: " +
             ", ".join(f"{reason}: {count}" for reason, count in reasons.most_common()) + ".", "",
             "## Наблюдавшиеся перемещения врагов", "",
             f"Появлений врагов в обзоре: {report['enemiesSeen']}. "
             "Смещения между соседними наблюдаемыми ходами: " +
             ", ".join(f"{steps} кл.: {count}" for steps, count in
                       sorted(report["enemyMoves"].items(), key=lambda item: -item[1])[:10]) + ".", "",
             "## События гибели", "",
             "| Раунд | Ход | Мышь | HP до хода | Потеря монет | Позиция | Ход | Признаки |",
             "|---|---:|---|---:|---:|---|---|---|"]
    for death in deaths:
        clues = []
        if death["trapEventHere"]:
            clues.append("событие ловушки на клетке")
        if death["nearbyEnemies"]:
            clues.append("враги ≤12: " + ", ".join(death["nearbyEnemies"][:3]))
        lines.append("| {round} | {turn} | {mouse} | {lastHp} | {lostCoins} | {position} | "
                     "{moveReason} | {clues} |".format(
                         **death, clues="; ".join(clues) or "источник не установлен"))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path)
    parser.add_argument("--output", type=Path, help="write Markdown report to this path")
    args = parser.parse_args(argv)
    archive = args.archive
    if archive is None:
        paths = sorted((HERE / "data").glob("run-*.jsonl.gz"))
        if not paths:
            parser.error("no replay archive in mouse/data")
        archive = paths[-1]
    report = analyze(archive)
    result = markdown(report, archive.name)
    if args.output:
        args.output.write_text(result, encoding="utf-8")
        print(args.output)
    else:
        print(result)


if __name__ == "__main__":
    main()
