# pysolarmanproxy-write

A small proxy between Modbus clients, such as Home Assistant, and a Solarman data logger on a solar inverter.
Many loggers handle only one connection well. The proxy keeps that one connection and lets several clients share it.

- **Reading:** clients talk Modbus TCP, or Modbus RTU over TCP. The proxy recognises which one.
- **No writing by default:** the normal port passes on only the functions 0x03 and 0x04, which read. Everything else is refused.
- **Write door:** a second port can let through a few checked settings of a Deye inverter. It is off by default. See [WRITE-DOOR.md](WRITE-DOOR.md).
- **Faults:** it connects again by itself and repeats a failed read, but never a write. When there is no answer, the client gets an error, not old values.

> **Tested only with a made-up logger and inverter, never with a real one.** Use it at your own risk, above all the write door.

There is no login. Every device in your network that can reach the port can read through it. Do not open the port to the internet.
The proxy does not protect the logger itself: a program that connects to the logger directly can still write.

## Install and run

Python 3.11 or newer, on a computer that is always on.

```bash
pip install git+https://github.com/RoskaricRo/pysolarmanproxy-write
export SOLARMAN_HOST=192.0.2.10      # address of your logger
export SOLARMAN_SERIAL=123456789     # serial number of the logger, not of the inverter
pysolarmanproxy-write
```

[.env.example](.env.example) has the same settings as a file. The program does not read that file by itself; `systemd` (`EnvironmentFile=`) and
Docker (`--env-file`) can. Never publish your own `.env`.

## Settings (environment variables)

| Name | Default | Meaning |
|---|---|---|
| `SOLARMAN_HOST` | needed | address of the logger |
| `SOLARMAN_SERIAL` | needed | serial number of the logger |
| `SOLARMAN_PORT` | 8899 | port of the logger |
| `SOLARMAN_MB_SLAVE_ID` | 1 | Modbus address of the inverter |
| `SOLARMAN_SOCKET_TIMEOUT` | 15 | seconds to wait for the logger |
| `SOLARMAN_V5_ERROR_CORRECTION` | no | passed on to pysolarmanv5 |
| `PROXY_LISTEN_HOST` | 0.0.0.0 | address to listen on |
| `PROXY_LISTEN_PORT` | 1502 | port that only reads |
| `PROXY_PROTOCOL_MODE` | auto | `auto`, `tcp` or `rtu` |
| `PROXY_REQUEST_TIMEOUT` | 20 | seconds for one try, with connecting |
| `PROXY_MAX_RETRIES` | 2 | more tries after a failed read |
| `PROXY_RETRY_BACKOFF_SECONDS` | 1.5 | pause before the next try; it grows with each try |
| `PROXY_CLIENT_IDLE_TIMEOUT` | 300 | seconds until a silent client is disconnected; 0 is never |
| `PROXY_LOG_LEVEL` | INFO | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

The settings of the write door are in [WRITE-DOOR.md](WRITE-DOOR.md).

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

Not connected with Deye or Solarman. Licence: [MIT](LICENSE).
