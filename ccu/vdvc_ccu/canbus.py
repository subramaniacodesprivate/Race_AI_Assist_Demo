"""Creates the python-can bus from environment configuration.

CAN_INTERFACE:
  socketcan      (default) Linux SocketCAN, channel vcan0. Works with candump/cansniffer.
  udp_multicast  fallback when the vcan kernel module is unavailable. All processes on the
                 host share a multicast "bus". candump will not see these frames.
  virtual        in-process bus, used by the unit tests.
"""

from __future__ import annotations

import os

import can


def make_bus(receive_own_messages: bool = False) -> can.BusABC:
    interface = os.environ.get("CAN_INTERFACE", "socketcan")
    if interface == "socketcan":
        channel = os.environ.get("CAN_CHANNEL", "vcan0")
        return can.Bus(interface="socketcan", channel=channel, receive_own_messages=receive_own_messages)
    if interface == "udp_multicast":
        from can.interfaces.udp_multicast import UdpMulticastBus

        channel = os.environ.get("CAN_CHANNEL", UdpMulticastBus.DEFAULT_GROUP_IPv4)
        return can.Bus(interface="udp_multicast", channel=channel, receive_own_messages=receive_own_messages)
    if interface == "virtual":
        channel = os.environ.get("CAN_CHANNEL", "vdvc")
        return can.Bus(interface="virtual", channel=channel, receive_own_messages=receive_own_messages)
    raise ValueError(f"unsupported CAN_INTERFACE {interface!r}")
