"""Получить состояние поля Snake3D без команды движения."""

import json
import argparse
import os
import tempfile
import time
from getpass import getpass
from pathlib import Path
from uuid import uuid4

from curl_cffi import requests
from curl_cffi.requests.exceptions import RequestException, Timeout
from strategy import PlanningDeadline, choose_moves, fast_safe_moves, observe
from deaths import save_deaths
from telemetry import ReplayArchive, TickJournal
from third_snake import observe_third


# A poll has no known tick deadline yet. Cold TLS/proxy setup can exceed one tick;
# only the command request is capped by the current tick's actual deadline.
POLL_TIMEOUT_S = 5.0
RETRY_DELAY_S = 0.25
API_URL = "https://games.datsteam.dev/api/move"


def save_snapshot(output, state):
    """Читатель видит только целый JSON. Временный файл свой у каждого процесса."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".tmp",
                                         delete=False, mode="w", encoding="utf-8") as file:
            tmp = Path(file.name)
            json.dump(state, file, ensure_ascii=False, separators=(",", ":"))
        for attempt in range(3):
            try:
                os.replace(tmp, output)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.02)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def game_errors(state, stage):
    return [{"stage": stage, "message": str(message)[:240]}
            for message in state.get("errors", [])[:10]]


def transport_error(error, stage):
    response = getattr(error, "response", None)
    return {"stage": stage, "type": type(error).__name__,
            "http_status": response.status_code if response is not None else None}


def inactive_round(response):
    if response is None or response.status_code != 400:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    message = str(payload.get("error") or payload.get("message") or "").lower()
    return payload.get("errCode") == 23 or "no active game" in message


def tick_row(state, previous, last_turn, mode, source, request_ms, pending_errors):
    reset = last_turn is not None and state["turn"] < last_turn
    continuous = previous is not None and not reset and state["turn"] > previous["turn"]
    old_deaths = ({snake["id"]: snake["deathCount"] for snake in previous["snakes"]}
                  if continuous else {})
    prior_snakes = {snake["id"]: snake for snake in previous["snakes"]} if continuous else {}
    prior_food = ({tuple(fruit["c"]): fruit for fruit in previous["food"]}
                  if previous is not None and state["turn"] == previous["turn"] + 1 else {})
    snake_metrics = []
    for slot, snake in enumerate(state["snakes"], 1):
        head = snake["geometry"][0] if snake["geometry"] else None
        old = prior_snakes.get(snake["id"])
        growth = len(snake["geometry"]) - len(old["geometry"]) if old else None
        old_alive = old is not None and old["status"] == "alive"
        found = prior_food.get(tuple(head)) if head is not None and old_alive else None
        picked = snake["status"] == "alive" and old_alive and (found is not None or growth > 0)
        snake_metrics.append({
            "slot": slot, "id": snake["id"], "status": snake["status"], "head": head,
            "length": len(snake["geometry"]), "death_count": snake["deathCount"],
            "body_growth": growth,
            "pickup": {"points_visible": found["points"] if found is not None else None,
                       "type": found.get("type") if found is not None else None,
                       "source": "visible_food" if found is not None else "body_growth"}
            if picked else None,
            "credited_points": None,
        })
    row = {
        "turn": state["turn"],
        "mode": mode,
        "points": state["points"],
        "score_delta": state["points"] - previous["points"] if continuous else None,
        "alive": sum(snake["status"] == "alive" for snake in state["snakes"]),
        "death_counts": [snake["deathCount"] for snake in state["snakes"]],
        "death_delta": sum(max(0, snake["deathCount"] - old_deaths.get(snake["id"],
                                                                  snake["deathCount"]))
                           for snake in state["snakes"]) if continuous else 0,
        "turn_gap": max(0, state["turn"] - last_turn - 1) if last_turn is not None and not reset else 0,
        "round_reset": reset,
        "tick_remain_ms": state["tickRemainMs"],
        "state_source": source,
        "state_request_ms": request_ms,
        "compute_ms": None,
        "command_request_ms": None,
        "send_margin_ms": None,
        "command": None,
        "command_sent": False,
        "command_status": "not_needed",
        "command_reply_turn": None,
        "emergency": False,
        "planning_fallback": False,
        "planning_budget_ms": None,
        "edge_allowed": None,
        "network_timeout_ms": None,
        "missed_deadline": False,
        "policy_version": "third_v1" if mode == "play" else None,
        "snake_metrics": snake_metrics,
        "unattributed_score_delta": None,
        "third_policy": None,
        "errors": [*pending_errors, *game_errors(state, "state")],
    }
    pickups = [metric for metric in snake_metrics if metric["pickup"] is not None]
    if row["score_delta"] is not None and row["death_delta"] == 0:
        if len(pickups) == 1:
            pickups[0]["credited_points"] = row["score_delta"]
        elif pickups and all(m["pickup"]["points_visible"] is not None for m in pickups) and sum(
                m["pickup"]["points_visible"] for m in pickups) == row["score_delta"]:
            for metric in pickups:
                metric["credited_points"] = metric["pickup"]["points_visible"]
        row["unattributed_score_delta"] = row["score_delta"] - sum(
            m["credited_points"] or 0 for m in snake_metrics)
    return row


def third_policy_row(record):
    if record is None:
        return None
    history = [cell for _, cell in list(record["history"])[-60:]]
    return {"goal": list(record["goal"]) if record.get("goal") else None,
            "eta": record.get("eta"), "expected_rate": record.get("expected_rate"),
            "reason": record.get("reason"), "loop": record.get("loop", False),
            "stalled_ticks": record.get("stalled_ticks", 0),
            "unique_60": len(set(history)), "observed_60": len(history),
            "ticks_since_pickup": record["turn"] - record["last_harvest_turn"],
            "pickup": record.get("last_pickup")}


def can_take_edge(budget, send_reserve, cautious_turns):
    """Use actual remaining time rather than a fixed RTT threshold."""
    return budget > send_reserve + 0.18 and cautious_turns == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="Обновлять поле каждый тик")
    mode.add_argument("--play", action="store_true", help="Обновлять поле и управлять змейками")
    args = parser.parse_args()
    token = getpass("Токен Snake3D (ввод скрыт; нажмите Enter): ").strip()
    output = Path(__file__).with_name("example_response.json")
    journal = None
    archive = None
    try:
        journal = TickJournal(output.parent, secrets=(token,))
    except OSError as error:
        print(f"Журнал недоступен: {error}", flush=True)
    try:
        archive = ReplayArchive(output.parent,
                                journal.run_id if journal is not None else uuid4().hex[:12],
                                secrets=(token,))
    except OSError as error:
        print(f"Архив состояний недоступен: {error}", flush=True)
    with requests.Session() as session:
        session.headers.update({"X-Auth-Token": token})

        def request(commands, timeout=0.9):
            reply = session.post(API_URL, json=commands,
                                 timeout=timeout)
            if reply.status_code >= 400:
                try:
                    payload = reply.json()
                    detail = payload.get("error") or payload.get("message") or payload
                except (ValueError, AttributeError):
                    detail = reply.text
                safe_detail = str(detail).replace(token, "[redacted]")[:500]
                print(f"Игровой сервер HTTP {reply.status_code}: {safe_detail}", flush=True)
            reply.raise_for_status()
            result = reply.json()
            if "turn" not in result:
                raise ValueError(f"Ответ без состояния поля: {result.get('errors')}")
            if result.get("errors"):
                print("Игровые ошибки:", result["errors"], flush=True)
            return result

        last_turn = None
        memory = {}
        previous = None
        actions = {}
        delay = RETRY_DELAY_S
        pending = None
        cautious_turns = 0
        command_rtt = 0.15
        pending_errors = []
        mode_name = "play" if args.play else "watch" if args.watch else "once"
        try:
            while True:
                row = None
                try:
                    if pending is None:
                        started = time.monotonic()
                        state = request({"snakes": []}, timeout=POLL_TIMEOUT_S)
                        received = time.monotonic()
                        transit = (received - started) / 2
                        state_request_ms = round((received - started) * 1000)
                        state_source = "poll"
                    else:
                        state, received, transit = pending
                        pending = None
                        state_request_ms = None
                        state_source = "command_reply"
                    deadline = received + state["tickRemainMs"] / 1000 - transit
                    if state["turn"] != last_turn:
                        row = tick_row(state, previous, last_turn, mode_name, state_source,
                                       state_request_ms, pending_errors)
                        pending_errors = []
                        if last_turn is not None and state["turn"] != last_turn + 1:
                            cautious_turns = 4
                        last_turn = state["turn"]
                        prior_state, prior_actions = previous, actions
                        previous = state
                        actions = {}
                        try:
                            if args.play:
                                budget = deadline - time.monotonic()
                                computing = time.monotonic()
                                reserve = max(0.12, min(0.35, command_rtt * 1.5))
                                reliable = can_take_edge(budget, reserve, cautious_turns)
                                row["edge_allowed"] = reliable
                                plan_until = deadline - reserve
                                row["planning_budget_ms"] = max(0, round((plan_until - computing) * 1000))
                                try:
                                    for teammate in state["snakes"]:
                                        if teammate["status"] == "alive" and teammate["geometry"]:
                                            observe(memory, teammate, state["turn"])
                                    observe_third(state, memory, prior_state)
                                    fallback, safety = fast_safe_moves(
                                        state, stop_at=max(computing + 0.015, plan_until),
                                        depth=3 if budget < 0.22 else 6, memory=memory)
                                    command = fallback
                                    rescue = True
                                    if time.monotonic() < plan_until:
                                        try:
                                            command = choose_moves(state, memory, stop_at=plan_until,
                                                                   allow_edge=reliable, safety=safety)
                                            rescue = False
                                        except PlanningDeadline:
                                            row["planning_fallback"] = True
                                    else:
                                        row["planning_fallback"] = True
                                except Exception as error:
                                    row["command_status"] = "compute_error"
                                    row["errors"].append({"stage": "compute", "type": type(error).__name__})
                                    raise
                                finally:
                                    row["compute_ms"] = round((time.monotonic() - computing) * 1000)
                                row["command"] = command
                                row["emergency"] = rescue
                                cautious_turns = max(0, cautious_turns - 1)
                                routes = {c["id"]: ([] if rescue else memory.get(c["id"], {}).get("route", []))
                                          for c in command["snakes"]}
                                third_id = state["snakes"][2]["id"] if len(state["snakes"]) >= 3 else None
                                third_decision = third_policy_row(memory.get("_third_policy"))
                                # Для экстренного поворота используем оставшееся окно даже
                                # при неопределённой задержке; уже устаревшие снимки пропускаем.
                                send_until = deadline - 0.02
                                row["send_margin_ms"] = round((deadline - time.monotonic()) * 1000)
                                if command["snakes"] and time.monotonic() < send_until - 0.02:
                                    actions = {c["id"]: {"direction": c["direction"],
                                                         "route": routes[c["id"]], "emergency": rescue,
                                                         "policy": third_decision if c["id"] == third_id else None,
                                                         "status": "Отправлена, применение неизвестно"}
                                               for c in command["snakes"]}
                                    sent = time.monotonic()
                                    row["command_sent"] = True
                                    row["command_status"] = "sent"
                                    for action in actions.values():
                                        action["decision_ms"] = round((sent-received)*1000)
                                    timeout = min(0.9, max(0.01, send_until - sent))
                                    row["network_timeout_ms"] = round(timeout * 1000)
                                    try:
                                        receipt = request(command, timeout=timeout)
                                    except RequestException as error:
                                        row["command_status"] = "request_failed"
                                        row["errors"].append(transport_error(error, "command_request"))
                                        raise
                                    finally:
                                        row["command_request_ms"] = round((time.monotonic() - sent) * 1000)
                                        command_rtt = 0.8 * command_rtt + 0.2 * (time.monotonic() - sent)
                                    arrived = time.monotonic()
                                    row["command_reply_turn"] = receipt["turn"]
                                    row["errors"].extend(game_errors(receipt, "command_reply"))
                                    if receipt["turn"] > state["turn"]:
                                        pending = receipt, arrived, (arrived - sent) / 2
                                        cautious_turns = 4
                                        row["command_status"] = "reply_next_tick"
                                    elif receipt.get("errors"):
                                        row["command_status"] = "game_errors"
                                    else:
                                        row["command_status"] = "accepted_current_tick"
                                    for action in actions.values():
                                        action["reply_turn"] = receipt["turn"]
                                        action["errors"] = receipt.get("errors", [])
                                        if receipt["turn"] == state["turn"] and not action["errors"]:
                                            action["status"] = "Ответ без ошибок в том же тике"
                                elif command["snakes"]:
                                    row["missed_deadline"] = True
                                    row["command_status"] = "missed_deadline"
                                    print("Не успели к концу тика: продолжение по прежней скорости.", flush=True)
                                    actions = {c["id"]: {"status": "Пропущен дедлайн, команда не отправлена",
                                                        "route": routes[c["id"]], "emergency": rescue,
                                                        "policy": third_decision if c["id"] == third_id else None}
                                               for c in command["snakes"]}
                                else:
                                    row["command_status"] = "no_command"
                                print("Аварийный манёвр" if rescue else "Планы сбора: " + str(list(routes.values())), flush=True)
                            else:
                                observe_third(state, memory, prior_state)
                                row["command_status"] = mode_name
                        except Exception as error:
                            if row["command_status"] not in ("compute_error", "request_failed"):
                                row["command_status"] = "processing_error"
                                row["errors"].append({"stage": "play", "type": type(error).__name__})
                            raise
                        finally:
                            row["third_policy"] = third_policy_row(memory.get("_third_policy"))
                            if journal is not None:
                                try:
                                    journal.record(row)
                                except OSError as error:
                                    print(f"Не удалось записать телеметрию: {error}", flush=True)
                            if archive is not None:
                                try:
                                    archive.record(state, row)
                                except OSError as error:
                                    print(f"Не удалось записать архив состояния: {error}", flush=True)
                            try:
                                save_deaths(output.parent / "deaths", prior_state, state, prior_actions,
                                            run_id=journal.run_id if journal is not None else
                                            archive.run_id if archive is not None else None)
                            except OSError as error:
                                print(f"Не удалось сохранить разбор: {error}", flush=True)
                            print(f"Ход {state['turn']} · очки {state['points']}", flush=True)
                            try:
                                save_snapshot(output, state)
                            except OSError as error:
                                if not (args.play or args.watch):
                                    raise
                                print(f"Пропущен кадр карты: {error}", flush=True)
                    delay = RETRY_DELAY_S
                except RequestException as error:
                    cautious_turns = 4
                    if row is None:
                        pending_errors.append(transport_error(error, "state_request"))
                    response = getattr(error, "response", None)
                    status = response.status_code if response is not None else None
                    waiting_for_round = inactive_round(response)
                    retryable = (isinstance(error, Timeout) or status in (None, 0, 429)
                                 or status is not None and 500 <= status < 600
                                 or waiting_for_round)
                    if not retryable:
                        raise
                    if not (args.play or args.watch):
                        raise
                    retry = response.headers.get("Retry-After", "") if response is not None else ""
                    wait = max(delay, int(retry)) if retry.isascii() and retry.isdigit() else delay
                    if waiting_for_round:
                        wait = max(wait, 5)
                    print(f"Связь: {error}. Запрошу состояние через {wait} с.", flush=True)
                    time.sleep(wait)
                    delay = min(4, 2 * delay)
                    continue
                if not (args.play or args.watch):
                    break
                if pending is None:
                    time.sleep(max(0.05, deadline - time.monotonic() + 0.02))
        finally:
            if journal is not None:
                try:
                    journal.close()
                except OSError as error:
                    print(f"Не удалось завершить журнал: {error}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nБот остановлен.")
