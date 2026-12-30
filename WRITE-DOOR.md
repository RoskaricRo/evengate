# The write door

A second port in the proxy. It can let through the few settings that [Evenpeak](https://github.com/RoskaricRo/evenpeak) changes, and nothing else.
The registers are those of a Deye three-phase hybrid inverter with a high-voltage battery. Other models can use other registers: do not open the door for them.
Port 1502 only reads, whatever is set here. Without the settings below there is no door.

**Tested only with a made-up logger. It has never written to a real inverter.**

## What can pass

| Register | Setting | Allowed values |
|---|---|---|
| 191 | Grid Peak shaving | 1000 W to `PROXY_WRITE_MAX_GRID_W` |
| 128 | Battery Grid Charging Current | 1 A to `PROXY_WRITE_MAX_CHARGE_A` |
| 166 to 171 | Program 1 to 6 SOC | `PROXY_WRITE_MIN_SOC` to 100 % |
| 172 to 177 | Program 1 to 6 Charging | 0 (Disabled) or 1 (Grid) |

Only function 0x10, one register at a time, only for the inverter's own Modbus address, and only from the addresses you name.
A wrong value is refused, never corrected.

## What it does with each write

1. Reads the present value. If it is already right, nothing is written.
2. Writes once. It never repeats a write.
3. Reads the value back, and reports success only when the new value is really there.
4. If that is in doubt, it refuses further writes for 60 seconds. Solarman repeats a failed write by itself, and this stops it.

It also refuses more than 40 writes in 10 minutes or 700 in 24 hours, and a write that waited over 10 seconds for the logger.
Evenpeak stops itself at 600 a day. The count starts again when the proxy restarts. Every change and every refusal is in the proxy's log.

## Settings (environment variables)

| Name | Default | Meaning |
|---|---|---|
| `PROXY_WRITE_PORT` | none | port of the door, for example 1503. Without it there is no door |
| `PROXY_WRITE_OPEN` | `no` | `yes` opens it. While closed, the port only reads |
| `PROXY_WRITE_CLIENTS` | none | IP address of Home Assistant; several with commas. Needed to open |
| `PROXY_WRITE_MAX_GRID_W` | 5000 | the same as the highest value of `limits` in Evenpeak |
| `PROXY_WRITE_MIN_SOC` | 21 | the same as `lowest_level` in Evenpeak |
| `PROXY_WRITE_MAX_CHARGE_A` | 10 | the same as `highest_grid_charge_current` in Evenpeak |
| `PROXY_WRITE_MAX_PER_DAY` | 700 | |

A mistake in these settings keeps the door closed, and reading goes on. The log says what is wrong.
When you raise a limit in Evenpeak, raise it here too. Otherwise the write is refused and Evenpeak pauses.

## Switching over, later

Solarman reads and writes through one connection, so it must use the new port for both.

1. If you already use another proxy, keep it, so that you can go back. Install this one with `PROXY_WRITE_PORT=1503` and without `PROXY_WRITE_OPEN`.
2. In Home Assistant, set the port of the Solarman device to 1503. All values must still arrive. Nothing can be written yet.
3. While Evenpeak is still in `rehearse`, change one Program SOC by hand in Solarman. It must fail, and the proxy's log shows
   the address it came from. Use that address for `PROXY_WRITE_CLIENTS`. With Docker it can be an address of Docker itself;
   then every program that arrives through that same address can write the listed settings.
4. Stop Copilot and check for a day that it changes nothing. Battery Max Charging Current (register 108) must be back at its
   normal value. Copilot sometimes leaves it at 1 A, and the door does not let it be changed.
5. Set `PROXY_WRITE_OPEN=yes`, restart the proxy, and then follow "Switch it on step by step" in Evenpeak's control mode page.

**To go back:** set Evenpeak to `observe`, and set Solarman's port to 1502. Then no program can write through Solarman.

## Tests

`pip install ".[test]"`, then `python -m pytest`.
