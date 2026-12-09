from vdvc_ccu.codec import Codec, crc8_j1850, e2e_crc


def test_crc8_j1850_reference_vector():
    # AUTOSAR CRC library spec: CRC8 SAE-J1850 of 00 00 00 00 is 0x59, of F2 01 83 is 0x37
    assert crc8_j1850(bytes([0, 0, 0, 0])) == 0x59
    assert crc8_j1850(bytes([0xF2, 0x01, 0x83])) == 0x37


def test_request_roundtrip_and_crc():
    c = Codec()
    levels = {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 6, "esp_stabilization": 2}
    data = c.encode_request(levels, seq=1, confirmed=False, counter=3)
    assert len(data) == 8
    assert data[0] == 0x65 and data[1] == 0x67 and data[2] == 0x02 and data[3] == 0x01
    assert data[7] == e2e_crc(0x3A0, data)
    dec = c.decode(0x3A0, data)
    assert dec.crc_ok
    assert c.request_levels(dec.signals) == levels
    corrupted = bytearray(data)
    corrupted[1] ^= 0x10
    assert not c.decode(0x3A0, bytes(corrupted)).crc_ok


def test_status_roundtrip():
    c = Codec()
    levels = {"balance": 4, "brake_balance": 5, "steering_response": 6, "traction_control": 8, "esp_stabilization": 6}
    data = c.encode_status(levels, applied_seq=4, esp_state=1, reject_reason=0, rejected_seq=0, counter=9)
    dec = c.decode(0x3A1, data)
    assert dec.crc_ok and c.status_levels(dec.signals) == levels and dec.signals["AppliedSeqId"] == 4


def test_byte_map():
    m = Codec().byte_map(0x3A0)
    assert m[0] == ["BalanceLvlReq", "BrkBalLvlReq"]
    assert "ReqSeqId" in m[3] and "ReqCRC" in m[7]
