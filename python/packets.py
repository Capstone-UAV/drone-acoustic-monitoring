"""
Packet parser shared by every viewer. Matches the Block struct in mic_logger.ino / accel_logger.ino.

Packet (little-endian):
  uint8  magic[2]       0xA5 0x5B  (0xA5 0x5A = old firmware without CRC)
  uint8  boardId
  uint8  numCh
  uint16 samplesPerBlock
  uint32 seq
  uint32 tStartUs
  uint16 data[samplesPerBlock * numCh]
  uint16 crc            CRC-16/CCITT-FALSE over everything before it
"""
from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass

import numpy as np

MAGIC = b"\xA5\x5B"
OLD_MAGIC = b"\xA5\x5A"
HDR = struct.Struct("<2sBBHII")  # magic, boardId, numCh, samplesPerBlock, seq, tStartUs
CRC = struct.Struct("<H")
ADC_MAX = 4095
OLD_FIRMWARE_MSG = "board runs old firmware (no CRC), upload the current sketch"


@dataclass(frozen=True)
class Packet:
    board: int
    nch: int
    spb: int
    seq: int
    t_us: int
    data: np.ndarray  # shape (spb, nch), uint16


def crc16(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


class Parser:
    """Feed raw serial bytes in, get whole verified packets out.

    A packet that fails its CRC (or holds a value no 12-bit ADC can produce) is
    dropped and counted in `corrupt`. Only its 2 magic bytes are skipped, so if a
    byte went missing mid-packet the next real packet is still found.
    """

    def __init__(self) -> None:
        self.buf = bytearray()
        self.corrupt = 0
        self.packets = 0
        self.old_firmware = False

    def feed(self, raw: bytes) -> list[Packet]:
        buf = self.buf
        buf += raw
        out = []
        while True:
            i = buf.find(MAGIC)
            if i < 0:
                self._check_old(buf)
                del buf[:-1]
                break
            if i > 0:
                del buf[:i]
            if len(buf) < HDR.size:
                break
            _, board, nch, spb, seq, t = HDR.unpack_from(buf)
            if not (1 <= nch <= 16 and 1 <= spb <= 1024):
                del buf[:2]  # false match (boot text etc.)
                continue
            body = HDR.size + spb * nch * 2
            size = body + CRC.size
            if len(buf) < size:
                break
            (crc,) = CRC.unpack_from(buf, body)
            if crc != crc16(bytes(buf[:body])):
                self.corrupt += 1
                del buf[:2]
                continue
            data = np.frombuffer(bytes(buf[HDR.size:body]), dtype="<u2").reshape(spb, nch)
            if data.max() > ADC_MAX:
                self.corrupt += 1
                del buf[:2]
                continue
            del buf[:size]
            self.packets += 1
            out.append(Packet(board, nch, spb, seq, t, data))
        return out

    def _check_old(self, buf: bytearray) -> None:
        if self.packets == 0 and not self.old_firmware:
            i = buf.find(OLD_MAGIC)
            if 0 <= i <= len(buf) - HDR.size:
                _, _, nch, spb, _, _ = HDR.unpack_from(buf, i)
                self.old_firmware = 1 <= nch <= 16 and spb == 64
