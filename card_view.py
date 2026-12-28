"""Render bounded public tag data locally. Never open a scanned URI."""

_PROTOCOLS = ("", "Jewel / Type 1", "MIFARE / Type 2", "FeliCa / Type 3",
              "ISO 14443 A", "NFC-DEP", "ISO 14443 B", "ISO 15693 / Type 5")
_STATUS = {
    "ok": "Read complete",
    "partial": "Partial read. Only the bytes received are shown.",
    "restricted": "Access restricted. Protected data requires authorization.",
    "metadata": "Card details only. Content reading is unavailable for this protocol.",
    "unavailable": "No public NDEF data returned. The card may be protected, unsupported or out of range.",
}
_FIELDS = (("uid", "NFCID1 / UID"), ("iso_uid", "ISO 15693 UID"), ("atqa", "ATQA"),
           ("sak", "SAK"), ("ats", "ATS"), ("sensb", "SENSB_RES"),
           ("sensf", "SENSF_RES"), ("dsfid", "DSFID"))
_PREFIXES = ("", "http://www.", "https://www.", "http://", "https://", "tel:", "mailto:")


def _type2_message(data):
    pos = 0
    while pos < len(data):
        kind = data[pos]
        pos += 1
        if kind == 0:
            continue
        if kind == 0xfe or pos >= len(data):
            break
        size = data[pos]
        pos += 1
        if size == 255:
            size = int.from_bytes(data[pos:pos+2], "big")
            pos += 2
        if kind == 3:
            return data[pos:pos+size]
        pos += size
    return b""


def _records(data):
    while len(data) >= 3:
        flags, type_size = data[:2]
        if flags & 0x20:  # Chunked records are shown as raw bytes.
            break
        pos = 3 if flags & 0x10 else 6
        size = int.from_bytes(data[2:pos], "big")
        if pos + bool(flags & 8) > len(data):
            break
        id_size = data[pos] if flags & 8 else 0
        pos += bool(flags & 8)
        kind = data[pos:pos+type_size]
        pos += type_size + id_size
        if pos + size > len(data):
            break
        payload = data[pos:pos+size]
        if flags & 7 == 1 and payload:
            code = payload[0]
            if kind == b'T':
                encoding = "utf-16" if code & 128 else "utf-8"
                yield "Text", payload[1+(code & 63):].decode(encoding, "replace")
            elif kind == b'U' and code < len(_PREFIXES):
                yield "URI", _PREFIXES[code] + payload[1:].decode("utf-8", "replace")
        if flags & 64:
            break
        data = data[pos+size:]


def format_card(card):
    protocol = card["protocol"]
    lines = [_PROTOCOLS[protocol], _STATUS[card["status"]], ""]
    for key, label in _FIELDS:
        if card.get(key):
            lines.append(f"{label}    {bytes.fromhex(card[key]).hex(' ').upper()}")
    data = bytes.fromhex(card["data"])
    if data:
        message = _type2_message(data) if protocol == 2 else data
        for label, value in _records(message):
            clean = "".join(c if c.isprintable() else " " for c in value)
            lines.extend(("", label, clean))
        source = "Type 2 user memory" if protocol == 2 else "NDEF message"
        lines.extend(("", f"{source}  ·  {len(data)} bytes"))
        for offset in range(0, len(data), 16):
            lines.append(f"{offset:04X}  {data[offset:offset+16].hex(' ').upper()}")
    elif card["status"] == "ok":
        lines.append("Empty message")
    return "\n".join(lines)
