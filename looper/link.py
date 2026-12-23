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
        return "tap", event.index
    if event.type == protocol.BUTTON and event.index == protocol.PAD_BANK_BUTTON and event.value:
        return ("next_bank",)
    if event.type == protocol.BUTTON and event.index == protocol.STOP_BUTTON and event.value:
        return ("stop",)
    if event.type == protocol.BUTTON and event.index == protocol.SHIFT_BUTTON:
        return "set_shift", bool(event.value)
    if event.type == protocol.KNOB:
        return "turn", event.index, event.value
    return None


async def session(client, player):
    """One connection, until it drops."""
    def on_event(_characteristic, data):
        c = command(bytes(data))
        if c:
            player.commands.put(c)

    player.commands.put(("set_shift", False))  # its release is lost if the link dropped
    await client.start_notify(protocol.EVENTS_UUID, on_event)
    player.pad = "connected"
    sent = None
    while client.is_connected:
        state = player.snapshot  # changes on every beat, so it is also the heartbeat
        if state != sent:
            await client.write_gatt_char(protocol.STATE_UUID, state, response=False)
            sent = state
        await asyncio.sleep(POLL)


async def bluetoothctl(*args):
    process = await asyncio.create_subprocess_exec("bluetoothctl", *args, stdout=asyncio.subprocess.PIPE)
    out, _ = await asyncio.wait_for(process.communicate(), 10)
    return out.decode(errors="replace")


async def release_stale(run_command=bluetoothctl):
    """Disconnects a pad the system still holds, say from before a restart.

    A connected pad stops advertising, so scanning would never find it again.
    """
    for line in (await run_command("devices", "Connected")).splitlines():
        words = line.split()
        if len(words) > 1 and words[0] == "Device":
            if protocol.SERVICE_UUID in await run_command("info", words[1]):
                await run_command("disconnect", words[1])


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
            else:
                await release_stale()
        except Exception as e:  # BlueZ raises many kinds; the looper must keep playing
            player.pad = f"error: {e}"
        await asyncio.sleep(2)


def start(player):
    threading.Thread(target=lambda: asyncio.run(run(player)), daemon=True).start()
