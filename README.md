# Evengate

The companion of [Evenpeak](https://github.com/RoskaricRo/evenpeak): the gate in front of the inverter that lets only safe changes through. It also works without Evenpeak.

A small proxy between Modbus clients, such as Home Assistant, and a Solarman data logger on a solar inverter.
Many loggers handle only one connection well. The proxy keeps that one connection and lets several clients share it.

- **Reading:** clients talk Modbus TCP, or Modbus RTU over TCP. The proxy recognises which one.
- **No writing by default:** the normal port passes on only the functions 0x03 and 0x04, which read. Everything else is refused.
- **Write door:** a second port can let through a few checked settings of a Deye inverter. It is off by default. See [WRITE-DOOR.md](WRITE-DOOR.md).
- **Watchdog:** when the program that writes falls silent, the proxy writes safe settings. Also in [WRITE-DOOR.md](WRITE-DOOR.md).
- **Faults:** it connects again by itself and repeats a failed read, but never a write. When there is no answer, the client gets an error, not old values.

> **Reading was tested once for 15 minutes with a real logger, on a Synology. Writing was tested only with a made-up logger and inverter.**
> Use it at your own risk, above all the write door.

There is no login. Every device in your network that can reach the port can read through it. Do not open the port to the internet.
The proxy does not protect the logger itself: a program that connects to the logger directly can still write.

## Install and run

Python 3.11 or newer, on a computer that is always on.

```bash
pip install git+https://github.com/RoskaricRo/evengate
export SOLARMAN_HOST=192.0.2.10      # address of your logger
export SOLARMAN_SERIAL=123456789     # serial number of the logger, not of the inverter
evengate
```

[.env.example](.env.example) has the same settings as a file. The program does not read that file by itself; `systemd` (`EnvironmentFile=`) and
Docker (`--env-file`) can. Never publish your own `.env`.

## With Docker

For a NAS or any other server that is always on. Best is another machine than the one with Home Assistant: the watchdog can't help when both stop together.

1. Copy this folder to the server. Copy `.env.example` to `.env` and fill it in.
2. In the folder: `docker-compose up -d --build` (newer Docker: `docker compose up -d --build`). Building needs the internet once; running does not.
3. `docker logs evengate` shows whether it reaches the logger.

- The container uses the network of the server itself. The ports in `.env` must be free there. This way the proxy sees the real address of Home Assistant, which the write door needs.
- The volume `state` is the memory of the watchdog. Keep it when you make a new container.
- After a change in `.env`, run step 2 again. A restart alone does not read the file.
- The image is Alpine Linux, because newer images of other kinds often do not start on old servers. It was tested on a normal PC, with system calls
  switched off that Linux 3.10 does not have. On a real Synology it has only had that one short reading test. With DSM, install the Docker package and use SSH (`sudo docker-compose ...`).

**Another proxy for the same logger?** Some loggers accept several connections, others do not, and answers can get mixed up.
For a short test of reading you can try both at once. Stop the old one before you open the write door.

## Settings (environment variables)

| Name | Default | Meaning |
|---|---|---|
| `SOLARMAN_HOST` | needed | address of the logger |
| `SOLARMAN_SERIAL` | needed | serial number of the logger |
| `SOLARMAN_PORT` | 8899 | port of the logger |
| `SOLARMAN_MB_SLAVE_ID` | 1 | Modbus address of the inverter |
| `SOLARMAN_SOCKET_TIMEOUT` | 5 | seconds to wait for one answer. Solarman in Home Assistant waits about 14 seconds, so a lost answer can be asked again in time |
| `SOLARMAN_V5_ERROR_CORRECTION` | no | passed on to pysolarmanv5 |
| `PROXY_LISTEN_HOST` | 0.0.0.0 | address to listen on |
| `PROXY_LISTEN_PORT` | 1502 | port that only reads |
| `PROXY_PROTOCOL_MODE` | auto | `auto`, `tcp` or `rtu` |
| `PROXY_REQUEST_TIMEOUT` | 20 | seconds for one try, with connecting |
| `PROXY_MAX_RETRIES` | 2 | more tries after a failed read |
| `PROXY_RETRY_BACKOFF_SECONDS` | 1.5 | pause before the next try; it grows with each try |
| `PROXY_CLIENT_IDLE_TIMEOUT` | 300 | seconds until a silent client is disconnected; 0 is never |
| `PROXY_STATUS_PORT` | none | port of the page with the numbers of errors, for example 1504. Without it there is no page |
| `PROXY_LOG_LEVEL` | INFO | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

The settings of the write door are in [WRITE-DOOR.md](WRITE-DOOR.md).

## Numbers of errors

With `PROXY_STATUS_PORT=1504`, `http://192.0.2.20:1504/` gives the numbers since the start of the proxy as JSON:

| Name | Counts |
|---|---|
| `reads` | reads that a client got values for |
| `failed_tries` | single questions without a usable answer. The proxy tries a read again, so most are repaired and the client sees nothing |
| `read_errors` | reads that failed after all tries, or that the inverter refused |
| `writes` | writes that were sent and read back well |
| `write_errors` | allowed writes that did not work, or that are in doubt |
| `writes_refused` | everything that was not let through |
| `started`, `last_error` | Unix time. `last_error` is 0 when there was no read error or write error |

`watchdog` in the same answer is its state, see [WRITE-DOOR.md](WRITE-DOOR.md).

The page shows no address and no serial number. It has no login, like the reading port. `POST /alive` on this port is for the watchdog,
and only the addresses in `PROXY_WRITE_CLIENTS` can use it.
[Evenpeak](https://github.com/RoskaricRo/evenpeak) shows them on its Energy view: enter the address in Configure > Connection.

## Home Assistant

With the built-in Modbus integration:

```yaml
modbus:
  - name: inverter
    type: tcp            # or rtuovertcp
    host: 192.0.2.20     # the computer with the proxy
    port: 1502
```

With the Solarman integration, enter the address and port of the proxy, and choose Modbus TCP or Modbus RTU.

## Tests

```bash
pip install ".[test]"
python -m pytest
```

They use a made-up logger. No device is needed.

## Thanks

[pysolarmanv5](https://github.com/jmccrohan/pysolarmanv5) (MIT) speaks with the logger.
The idea and most names of the settings come from [ekeskin/pysolarmanproxy](https://github.com/ekeskin/pysolarmanproxy), so this proxy can take its place.
The code was written new for this project.

Created by [RoskaricRo](https://github.com/RoskaricRo), built with Claude.

Not connected with Deye or Solarman. Licence: [MIT](LICENSE).
