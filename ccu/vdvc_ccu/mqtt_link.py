"""MQTT connection from the CCU to AWS IoT Core (mutual TLS, X.509 device certificate).

Security choices:
  * client id == AWS IoT thing name (the IoT policy only allows that)
  * clean session: the broker does not queue commands while the CCU is offline
  * TLS 1.2+ with the system CA store (contains Amazon Root CA 1); the certificate and
    private key are read from files written by fetch-identity.sh (mode 0600, owned by vdvc)
  * plain TCP is only allowed for a broker on localhost (local development)
"""

from __future__ import annotations

import json
import logging
import os
import signal
import ssl
import threading

import paho.mqtt.client as mqtt

from .bridge import Bridge
from .canbus import make_bus

log = logging.getLogger("ccu-mqtt")


class MqttLink:
    def __init__(self, bridge_factory, thing_name: str, endpoint: str, port: int, cert: str | None, key: str | None, use_tls: bool = True):
        self.thing = thing_name
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=thing_name, protocol=mqtt.MQTTv311, clean_session=True)
        if use_tls:
            ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(certfile=cert, keyfile=key)
            self.client.tls_set_context(ctx)
        elif endpoint not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("plain MQTT is only allowed for a broker on localhost")
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.endpoint, self.port = endpoint, port
        self.bridge: Bridge = bridge_factory(self.publish)

    def publish(self, topic: str, body: dict, qos: int) -> None:
        self.client.publish(topic, json.dumps(body, separators=(",", ":")), qos=qos, retain=False)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("MQTT connect failed: %s", reason_code)
            return
        log.info("connected to %s as %s", self.endpoint, self.thing)
        client.subscribe(self.bridge.topic_cmd, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        log.warning("MQTT disconnected: %s (will reconnect)", reason_code)

    def _on_message(self, client, userdata, msg):
        if msg.topic == self.bridge.topic_cmd:
            try:
                self.bridge.handle_command(msg.payload)
            except Exception:  # noqa: BLE001
                log.exception("command handling failed")

    def run(self, stop: threading.Event) -> None:
        self.bridge.start()
        self.client.connect_async(self.endpoint, self.port, keepalive=30)
        self.client.loop_start()
        stop.wait()
        self.client.disconnect()
        self.client.loop_stop()
        self.bridge.stop()


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    thing = os.environ["VDVC_THING_NAME"]
    endpoint = os.environ["VDVC_IOT_ENDPOINT"]
    port = int(os.environ.get("VDVC_IOT_PORT", "8883"))
    use_tls = os.environ.get("VDVC_MQTT_TLS", "true").lower() != "false"
    cert = os.environ.get("VDVC_CERT_FILE", "/etc/vdvc/certs/device.pem.crt")
    key = os.environ.get("VDVC_KEY_FILE", "/etc/vdvc/certs/private.pem.key")
    bus = make_bus()
    link = MqttLink(lambda pub: Bridge(bus, thing, pub), thing, endpoint, port, cert if use_tls else None, key if use_tls else None, use_tls)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    link.run(stop)


if __name__ == "__main__":
    main()
