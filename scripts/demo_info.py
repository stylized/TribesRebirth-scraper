#!/usr/bin/env python3
"""Extract Tribes 1 demo metadata as JSON, one recording per line.

    python scripts/demo_info.py path/to/game.rec
    python scripts/demo_info.py path/to/Recordings > demos.jsonl

Players are the names connected at match start plus later arrivals, including
observers. If a match is only partially recorded, recorded_seconds reports the
visible portion and match_length_seconds is null unless the server gives a total.
Lengths come from the final scoreboard, a game clock confirmed by the end of
the round, or the timestamps of the start and mission change. Idle map loads
are omitted when the demo contains matches.
"""

import argparse
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path


def huffman_table():
    """Reproduce HuffmanProcessor::buildTables (darkstar/Core/code/bitstream.cpp)."""
    # csm_charFreqs is zero outside of TAB, LF and ASCII 32..126.
    frequencies = [0] * 256
    frequencies[9:11] = [329, 21]
    frequencies[32:127] = [
        2809, 68, 0, 27, 0, 58, 3, 62, 4, 7, 0, 0, 15, 65, 554, 3,
        394, 404, 189, 117, 30, 51, 27, 15, 34, 32, 80, 1, 142, 3, 142, 39,
        0, 144, 125, 44, 122, 275, 70, 135, 61, 127, 8, 12, 113, 246, 122, 36,
        185, 1, 149, 309, 335, 12, 11, 14, 54, 151, 0, 0, 2, 0, 0, 211,
        0, 2090, 344, 736, 993, 2872, 701, 605, 646, 1552, 328, 305, 1240,
        735, 1533, 1713, 562, 3, 1775, 1149, 1469, 979, 407, 553, 59, 279,
        31, 0, 0, 0, 68,
    ]
    weights = [f + 1 + (i < 128 and chr(i).isalnum()) for i, f in enumerate(frequencies)]
    nodes = list(range(256))
    while len(nodes) > 1:
        # Equal weights are resolved by the current array order. The last
        # entry takes the place of the removed node after each merge.
        a, b = sorted(range(len(nodes)), key=weights.__getitem__)[:2]
        keep, drop = min(a, b), max(a, b)
        nodes[keep] = (nodes[a], nodes[b])
        weights[keep] = weights[a] + weights[b]
        nodes[drop], weights[drop] = nodes[-1], weights[-1]
        nodes.pop()
        weights.pop()

    # The longest code is 16 bits. Look up one symbol at a time.
    table = [None] * 65536

    def fill(node, code, width):
        if isinstance(node, tuple):
            fill(node[0], code, width + 1)
            fill(node[1], code | (1 << width), width + 1)
        else:
            table[code::1 << width] = [(node, width)] * (65536 >> width)

    fill(nodes[0], 0, 0)
    return table


HUFFMAN = huffman_table()


class Bits:
    """Tribes packs the least significant bit first, even across bytes."""

    def __init__(self, data):
        self.data = int.from_bytes(data, "little")
        self.left = len(data) * 8

    def read(self, count=1):
        if self.left < count:
            raise ValueError("short event")
        value = self.data & ((1 << count) - 1)
        self.data >>= count
        self.left -= count
        return value

    def string(self):
        compressed = self.read()
        length = self.read(8)
        if not compressed:
            raw = self.read(length * 8).to_bytes(length, "little")
        else:
            raw = bytearray()
            for _ in range(length):
                char, width = HUFFMAN[self.data & 0xFFFF]
                self.data >>= width
                self.left -= width
                raw.append(char)
            if self.left < 0:
                raise ValueError("short Huffman string")
        return raw.decode("cp1252", "replace")


def packet_events(packet):
    """Read the EventManager section, before PlayerPSC and GhostManager."""
    bits = Bits(packet)
    read = bits.read
    for _ in range(2):  # current and maximum packet rate
        if read():
            read(20)
    if not read():
        return

    # netEventManager.cpp. The sequence number is omitted for consecutive
    # ordered events. There is no per-event length field.
    while read():
        guaranteed = read()
        if guaranteed and not read() and read():
            read(7)
        tag = 1024 + read(7)

        if tag == 1032:  # SimConsoleEvent
            args = [bits.string() for _ in range(read(5))]
            if args:
                command = args[0].lower()
                if command in ("minfo", "settime", "matchstarted", "missionchangenotify"):
                    yield command, args[1] if len(args) > 1 else ""
        elif tag == 1099:  # PlayerAddEvent (PlayerManager.cpp)
            player_id = read(32)
            read()  # isBaseRepType
            name = bits.string()
            bits.string()  # skin
            bits.string()  # voice
            read(33)  # gender, commander id
            if read():
                read(3)  # team
            yield "join", (player_id, name)
        elif tag == 1100:  # PlayerRemoveEvent
            yield "leave", 2048 + read(7)
        elif tag == 1107:  # PlayerSayEvent
            sender = read(12)
            read(5)
            message = bits.string()
            if sender == 0:
                message = message.strip().lower()
                if message == "match started.":
                    yield "matchstarted", ""
                elif message.startswith("match starts in "):
                    yield "countdown", ""
        # These two wire IDs differ from the provisional ones in FearDcl.h.
        elif tag == 1104:  # MissionResetEvent
            yield "reset", ""
        elif tag == 1113:  # TeamObjectiveEvent
            read(32)
            yield "objective", bits.string()

        # Consume unrelated events so later events in this packet are visible.
        elif tag == 1101:  # DeltaScore
            read(4 if read() else 7)
            read(32)
            bits.string()
        elif tag == 1103:  # TeamAdd
            read(64)
            bits.string()
            bits.string()
        elif tag == 1106:  # PlayerTeamChange
            read(11)
        elif tag == 1109:  # PlayerCommand
            read(12)
            if not read() and read():
                read(16)
                if read():
                    read(8)
                read(20)
            if read() and read():
                bits.string()
        elif tag == 1116:  # LocSound
            read(8)
            if read():
                read(26)
        elif tag in (1117, 1119, 1122):  # TargetName, Voice, PlayerSkin
            read(7)
            bits.string()
        elif tag == 1120:  # Sound
            read(20)
        elif tag == 1121:  # PingPL
            read(read(7) * 21)
        elif tag == 1061:  # SimPath
            read(10 if read() or read() else 32)
            read(32)
            if read():
                read()
                read(read(32) * 384)
        elif tag == 1112:  # DataBlockEvent
            # The last data blocks often share a packet with player joins.
            group = read(6)
            read(8)  # group size
            if read(8) == 255:  # empty group
                continue
            if group not in (28, 29):  # Lightning, RepairEffect
                return
            read(8)  # GameBaseData.mapFilter
            bits.string()  # map icon
            bits.string()  # description
            bits.string()  # ProjectileData.bulletShapeName
            read(17 * 32 + 2)  # projectile fields and flags
            read(6 * 32)  # beam fields
            bits.string()  # bitmap
        else:
            # Unknown payload size. Resume at the next framed packet.
            return


def next_move(data, pos, last_ms):
    """Recover locally from a damaged record using the 32 ms PlayerMove cadence."""
    for offset in range(pos + 1, min(pos + 4096, len(data) - 43)):
        if data[offset + 4:offset + 6] != b"\x01\x01":
            continue
        time_ms, = struct.unpack_from("<I", data, offset)
        if time_ms % 32 != 1 or abs(time_ms - last_ms) > 2000:
            continue
        following, dest = struct.unpack_from("<IB", data, offset + 38)
        if dest in (1, 255) and abs(following - time_ms) < 2000:
            return offset
    return None


def records(data, warnings):
    """PacketStream::processRecorder and PlayerPSC::processRecorderStream."""
    if len(data) < 12:
        raise ValueError("short demo header")
    client, server = struct.unpack_from("<II", data)
    if not 2049 <= client < 2176 or server not in (2048, 0x80000800):
        raise ValueError("not a Tribes 1 recording")
    # Some archived demos went through a text-mode transfer, which
    # inserted a CR before every LF, including in the binary headers.
    if data[:16384].count(b"\r\n") >= 10 and data.count(b"\n") == data.count(b"\r\n"):
        data = data.replace(b"\r\n", b"\n")
        warnings.append("reversed CRLF conversion in memory")
    # Some later recordings mark an extra two-byte header with the high bit.
    pos = 10 if server & 0x80000000 else 8
    last_ms = 0
    header = struct.Struct("<IBH")
    while pos + header.size <= len(data):
        time_ms, dest, size = header.unpack_from(data, pos)
        if time_ms == 0xFFFFFFFF:
            break
        if dest == 0xFF and 0 < size <= 1500:
            end = pos + header.size + size
        elif dest == 1 and data[pos + 5] in (0, 1) and abs(time_ms - last_ms) < 60000:
            # PlayerPSC has a one-byte flag instead of a length. A move
            # stores the 32-byte PlayerMove, an action a float and an int.
            end = pos + 6 + (32 if data[pos + 5] else 8)
        else:
            warnings.append(f"damaged record at byte {pos}")
            pos = next_move(data, pos, last_ms)
            if pos is None:
                break
            continue
        if end > len(data):
            break
        last_ms = max(last_ms, time_ms)
        # With no rate changes and no EventManager data, skip the packet.
        if dest == 0xFF and data[pos + header.size] & 7:
            yield time_ms, data[pos + header.size:end]
        pos = end
    if pos is not None and data[pos:pos + 4] != b"\xff" * 4:
        warnings.append("recording ends without a footer")
    yield last_ms, None


@dataclass
class Mission:
    loaded_ms: int
    players: set[str]
    name: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    total: int | None = None
    deadline_ms: int | None = None
    limit_seconds: int | None = None
    countdown: bool = False

    def update(self, time_ms, event, value, connected):
        if event == "join":
            player_id, name = value
            connected[player_id] = name
            self.players.add(name)
        elif event == "leave":
            connected.pop(value, None)
        elif event == "minfo":
            self.name = value
        elif event == "countdown":
            self.countdown = True
        elif event == "matchstarted" and self.start_ms is None:
            self.start_ms = time_ms
            self.players = set(connected.values())
            self.countdown = False
            # Some servers still display the previous scoreboard in warmup.
            self.end_ms = self.total = self.deadline_ms = None
        elif event == "settime" and not self.countdown:
            # game.cs sends negative seconds remaining, including updates
            # after an admin changes the time limit during play.
            try:
                remaining = round(-float(value) * 1000)
            except (ValueError, OverflowError):
                return
            deadline = time_ms + remaining
            if self.start_ms is not None:
                # Prefer the first server clock over accumulating local clock
                # drift. A limit change (in minutes) moves the deadline.
                if self.deadline_ms is None or abs(deadline - self.deadline_ms) > 30000:
                    self.limit_seconds = round((deadline - self.start_ms) / 1000)
            self.deadline_ms = deadline
        elif event == "objective":
            # objectives.cs supplies a total even if we joined in progress.
            total = re.search(r"Total match time:\s*(\d+):([0-5]\d)", value, re.I)
            if total:
                self.total = int(total[1]) * 60 + int(total[2])
                self.end_ms = time_ms
            elif "time limit reached" in value.lower():
                self.end_ms = time_ms
            if not self.name:
                name = re.search(r"Mission Name:\s*(?:<f\d>)?([^<(]+)", value, re.I)
                if name:
                    self.name = name[1].strip()

    def result(self, until_ms, changed):
        end = self.end_ms if self.end_ms is not None else until_ms
        start = self.start_ms if self.start_ms is not None else self.loaded_ms
        recorded = max(0, end - start) / 1000
        length = source = None
        if self.total is not None:
            length, source = self.total, "scoreboard"
        elif self.start_ms is not None and (changed or self.end_ms is not None):
            # The time-limit check runs about a second after zero. Use the
            # clock only when the observed end agrees with the last update.
            if (
                self.limit_seconds is not None and self.limit_seconds > 0
                and abs(end - self.deadline_ms) < 3000
            ):
                length, source = self.limit_seconds, "clock"
            else:
                length, source = recorded, "events"
        return {
            "map": self.name,
            "players": sorted(self.players, key=lambda s: (s.casefold(), s)),
            "match_length_seconds": length,
            "length_source": source,
            "recorded_seconds": recorded,
        }


def demo_info(data):
    warnings = []
    connected = {}
    matches = []
    clips = []
    mission = Mission(0, set())
    change_ms = None
    next_map = None

    def finish(time_ms, changed):
        # Servers often reload a map into an idle lobby after each round.
        played = any(v is not None for v in (mission.start_ms, mission.total, mission.deadline_ms))
        if mission.name and played:
            matches.append(mission.result(time_ms, changed))
        elif mission.name or (not clips and mission.players):
            clips.append(mission.result(time_ms, changed))

    for time_ms, packet in records(data, warnings):
        if packet is None:
            if change_ms is None:
                finish(time_ms, False)
            else:
                finish(change_ms, True)
            break
        try:
            for event, value in packet_events(packet):
                if event in ("missionchangenotify", "reset"):
                    # The change notification and reset describe one transition.
                    # The previous scoreboard can arrive a few packets later.
                    if change_ms is None:
                        change_ms = time_ms
                    if value:
                        next_map = value
                    continue
                if change_ms is not None and event != "objective":
                    finish(change_ms, True)
                    mission = Mission(change_ms, set(connected.values()), name=next_map)
                    change_ms = next_map = None
                mission.update(time_ms, event, value, connected)
        except ValueError:
            warnings.append(f"incomplete packet at {time_ms} ms")

    # A recording can stop during the initial roster transfer, before MInfo.
    results = matches or clips
    if not results:
        raise ValueError("no mission or player events found")
    if any(not item["map"] for item in results):
        warnings.append("mission name unavailable")
    info = {"recording_seconds": time_ms / 1000, "matches": results}
    if warnings:
        info["warnings"] = warnings
    return info


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("paths", type=Path, nargs="+", help=".rec files or recording directories")
    args = parser.parse_args()
    failed = False
    for path in args.paths:
        demos = sorted(path.glob("*.rec")) if path.is_dir() else [path]
        if not demos:
            print(f"{path}: no .rec files", file=sys.stderr)
            failed = True
        for demo in demos:
            try:
                info = demo_info(demo.read_bytes())
            except (ValueError, OSError) as exc:
                print(f"{demo}: {exc}", file=sys.stderr)
                failed = True
                continue
            print(json.dumps({"file": str(demo), **info}))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
