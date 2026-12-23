"""The Bluetooth link to the pad: presses in, lights out. Reconnects for ever.

Feeds the same commands to the player as the web page does.
"""
import asyncio
import threading

import protocol

POLL = 0.01  # how often to look for a changed light state


def command(data):
    """(engine method, args...) for an event from the pad, or None."""
    event = protocol.decode_event(data)
    if event is None:
        return None
    if event.type == protocol.PRESS:
        return "press", event.index
    if event.type == protocol.BUTTON and event.index == protocol.STOP_BUTTON and event.value:
        return ("stop",)
    if event.type == protocol.KNOB:
        return "turn", event.index, event.value
    return None


async def session(client, player):
    """One connection, until it drops."""
    def on_event(_characteristic, data):
        c = command(bytes(data))
        if c:
            player.commands.put(c)

    await client.start_notify(protocol.EVENTS_UUID, on_event)
    player.pad = "connected"
    sent = None
    while client.is_connected:
        state = player.snapshot  # changes on every beat, so it is also the heartbeat
        if state != sent:
            await client.write_gatt_char(protocol.STATE_UUID, state, response=False)
            sent = state
        await asyncio.sleep(POLL)


async def run(player):
    from bleak import BleakClient, BleakScanner

    def is_pad(_device, advert):
        # By service, never by address: the pad's address changes with its services.
        return protocol.SERVICE_UUID in advert.service_uuids

    while True:
        try:
            player.pad = "searching"
            device = await BleakScanner.find_device_by_filter(is_pad, timeout=5)
            if device:
                async with BleakClient(device) as client:
                    await session(client, player)
        except Exception as e:  # BlueZ raises many kinds; the looper must keep playing
            player.pad = f"error: {e}"
        await asyncio.sleep(2)


def start(player):
    threading.Thread(target=lambda: asyncio.run(run(player)), daemon=True).start()
