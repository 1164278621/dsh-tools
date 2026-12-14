# -*- coding: utf-8 -*-
r"""upnp.py -- 通过 UPnP/IGD 给路由器加端口映射（不用登录路由器）。

用法：
  python upnp.py discover             找路由器、打印它 WAN 口的外部 IP
  python upnp.py list                 列出已有映射
  python upnp.py map 18400 18400 192.168.31.143 [TCP|UDP|BOTH]
  python upnp.py unmap 18400 [TCP|UDP]
"""
import re
import socket
import sys
import urllib.request
import xml.etree.ElementTree as ET

SSDP_ADDR = ("239.255.255.250", 1900)
NS = "{urn:schemas-upnp-org:device-1-0}"


def ssdp_search():
    msg = ("M-SEARCH * HTTP/1.1\r\n"
           "HOST: 239.255.255.250:1900\r\n"
           'MAN: "ssdp:discover"\r\n'
           "MX: 2\r\n"
           "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(4)
    s.sendto(msg.encode(), SSDP_ADDR)
    locs = []
    try:
        while True:
            data, _ = s.recvfrom(4096)
            m = re.search(rb"LOCATION:\s*(\S+)", data, re.I)
            if m:
                loc = m.group(1).decode()
                if loc not in locs:
                    locs.append(loc)
    except socket.timeout:
        pass
    finally:
        s.close()
    return locs


def fetch(url, data=None, headers=None, timeout=6):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def find_control(loc):
    """在设备描述里找 WANIPConnection / WANPPPConnection 的 controlURL。"""
    xml = fetch(loc)
    root = ET.fromstring(xml)
    base = re.match(r"(https?://[^/]+)", loc).group(1)
    out = []
    for svc in root.iter(NS + "service"):
        st = svc.findtext(NS + "serviceType") or ""
        cu = svc.findtext(NS + "controlURL") or ""
        if "WANIPConnection" in st or "WANPPPConnection" in st:
            url = cu if cu.startswith("http") else base + cu
            out.append((st.split(":")[-2], url))
    return out


def soap(url, service, action, args):
    body = (f'<?xml version="1.0"?>'
            f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            f'<s:Body><u:{action} xmlns:u="urn:schemas-upnp-org:service:{service}:1">'
            + "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
            + f'</u:{action}></s:Body></s:Envelope>')
    headers = {"Content-Type": 'text/xml; charset="utf-8"',
               "SOAPAction": f'"urn:schemas-upnp-org:service:{service}:1#{action}"'}
    return fetch(url, body.encode(), headers)


def discover():
    locs = ssdp_search()
    if not locs:
        print("没找到 UPnP 路由器（SSDP 无响应）")
        return None
    for loc in locs:
        print("设备描述:", loc)
        try:
            ctrls = find_control(loc)
        except Exception as e:
            print("  解析失败:", e)
            continue
        for svc, url in ctrls:
            try:
                r = soap(url, svc, "GetExternalIPAddress", {})
                ip = re.search(r"<NewExternalIPAddress>([^<]*)<", r)
                print(f"  {svc}: 外网 IP = {ip.group(1) if ip else '?'}")
            except Exception as e:
                print(f"  {svc}: 取外网 IP 失败 {type(e).__name__}")
            return (svc, url)
    return None


def cmd_map(args):
    port_ext, port_int, ip = int(args[0]), int(args[1]), args[2]
    proto = (args[3] if len(args) > 3 else "BOTH").upper()
    d = discover()
    if not d:
        return 1
    svc, url = d
    protos = ["TCP", "UDP"] if proto == "BOTH" else [proto]
    for p in protos:
        try:
            soap(url, svc, "AddPortMapping", {
                "NewRemoteHost": "", "NewExternalPort": port_ext,
                "NewProtocol": p, "NewInternalPort": port_int,
                "NewInternalClient": ip, "NewEnabled": 1,
                "NewPortMappingDescription": "dl2-bt", "NewLeaseDuration": 0})
            print(f"已加映射 {p} {port_ext} -> {ip}:{port_int}")
        except Exception as e:
            print(f"加映射 {p} 失败: {getattr(e, 'code', '')} {e}")
    return 0


def cmd_list():
    d = discover()
    if not d:
        return 1
    svc, url = d
    i = 0
    while True:
        try:
            r = soap(url, svc, "GetGenericPortMappingEntry", {"NewPortMappingIndex": i})
        except Exception:
            break
        desc = re.search(r"<NewPortMappingDescription>([^<]*)<", r)
        ext = re.search(r"<NewExternalPort>([^<]*)<", r)
        proto = re.search(r"<NewProtocol>([^<]*)<", r)
        cli = re.search(r"<NewInternalClient>([^<]*)<", r)
        inn = re.search(r"<NewInternalPort>([^<]*)<", r)
        print(f"  {proto.group(1) if proto else ''} {ext.group(1) if ext else ''} -> "
              f"{cli.group(1) if cli else ''}:{inn.group(1) if inn else ''}  "
              f"[{desc.group(1) if desc else ''}]")
        i += 1
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    c = sys.argv[1]
    if c == "discover":
        discover()
    elif c == "list":
        cmd_list()
    elif c == "map":
        return cmd_map(sys.argv[2:])
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
