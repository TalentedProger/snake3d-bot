"""Локальный разбор по двум наблюдениям поля."""

import json
from pathlib import Path
from uuid import uuid4


def save_deaths(folder: Path, before, after, actions, run_id=None):
    if not before or after["turn"] <= before["turn"]:
        return
    old = {s["id"]: s for s in before["snakes"]}
    losses = []
    for number, snake in enumerate(after["snakes"], 1):
        prev = old.get(snake["id"])
        if not prev or snake["deathCount"] <= prev["deathCount"]:
            continue
        head = (prev.get("geometry") or [None])[0]
        move = actions.get(snake["id"], {})
        prior = prev.get("direction", prev.get("oldDirection"))
        rejected_dead = any(snake["id"] in str(msg) and "is dead" in str(msg)
                            for msg in move.get("errors", []))
        direction = prior if rejected_dead else move.get("direction", prior)
        cell = None
        clues = []
        if rejected_dead:
            clues.append("Сервер отклонил команду: змейка уже погибла. Проверен прежний курс.")
        if after["turn"] != before["turn"] + 1 or not head:
            clues.append("Пропуск наблюдений. Клетка столкновения неизвестна.")
        elif direction is not None:
            cell = [a + b for a, b in zip(head, direction)]
            if any(not 0 <= v < n for v, n in zip(cell, before["mapSize"])):
                clues.append("Расчётный шаг выводил за границу карты.")
            if cell in before["fences"]:
                clues.append("Перед ходом в расчётной клетке было препятствие.")
            for other in before["snakes"] + before["enemies"]:
                body = other.get("geometry") or []
                if not body:
                    continue
                if cell in body and not (other is prev and cell == head):
                    who = "своей змейки" if other in before["snakes"] else "соперника"
                    clues.append(f"В предыдущем кадре клетку занимал сегмент {who}.")
                if other is not prev and sum(abs(a-b) for a,b in zip(cell, body[0])) == 1:
                    clues.append("Другая голова могла войти в ту же клетку за этот ход.")
        if not clues:
            clues.append("По двум снимкам препятствие или участник столкновения не определены.")
        losses.append({"snake": number, "id": snake["id"], "head": head, "direction": direction,
                       "destination": cell, "command_status": move.get("status", "По прежней скорости"),
                       "reply_turn": move.get("reply_turn"), "errors": move.get("errors", []),
                       "emergency": move.get("emergency"), "decision_ms": move.get("decision_ms"),
                        "route": move.get("route", []), "policy": move.get("policy"),
                        "hypotheses": list(dict.fromkeys(clues))})
    if not losses:
        return
    folder.mkdir(exist_ok=True)
    path = folder / f"turn-{after['turn']}-{uuid4().hex[:8]}.json"
    report = {"run_id": run_id, "turn_before": before["turn"], "turn_after": after["turn"], "losses": losses,
              "before": before, "after": after}
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    for loss in losses:
        print(f"Гибель змейки №{loss['snake']}: {' '.join(loss['hypotheses'])} Разбор: {path}", flush=True)
