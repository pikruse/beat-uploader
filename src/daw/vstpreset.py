# src/daw/vstpreset.py
"""Write the VST3 state Ableton stores as a standard .vstpreset file."""
import struct


def build(class_id, component, controller=b""):
    chunks = [(b"Comp", component)] + ([(b"Cont", controller)] if controller else [])
    body, table, pos = b"", b"", 48
    for cid, data in chunks:
        table += cid + struct.pack("<qq", pos, len(data))
        body, pos = body + data, pos + len(data)
    return b"VST3" + struct.pack("<i", 1) + class_id.encode("ascii") + struct.pack("<q", pos) + body + b"List" + struct.pack("<i", len(chunks)) + table
