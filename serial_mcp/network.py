"""本机局域网地址发现与访问 URL 生成。"""

from __future__ import annotations

import ipaddress
import socket


def _is_usable_ipv4(address: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local)


def _default_route_ip() -> str | None:
    """通过 UDP connect 获取默认出口网卡地址（不会真正发送数据包）。"""
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1), ("192.168.1.1", 80)):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect(target)
            address = sock.getsockname()[0]
            if _is_usable_ipv4(address):
                return address
        except OSError:
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    return None


def get_local_ipv4_addresses() -> list[str]:
    """返回本机可供局域网访问的 IPv4 地址，默认出口地址排在最前。"""
    found: list[str] = []

    def add(address: str) -> None:
        if _is_usable_ipv4(address) and address not in found:
            found.append(address)

    primary = _default_route_ip()
    if primary:
        add(primary)

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM):
            add(str(info[4][0]))
    except OSError:
        pass

    # 部分 Windows 环境下主机名解析不到全部网卡，再补充网卡广播地址探测
    for probe in ("10.255.255.255", "192.168.255.255", "172.31.255.255"):
        if primary and len(found) >= 2:
            break
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.15)
            sock.connect((probe, 1))
            add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    return found


def _format_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def build_access_urls(host: str, port: int, *, scheme: str = "http") -> dict[str, list[str] | str]:
    """根据监听地址生成本机 / 局域网访问 URL。

    返回 ``{"local": "...", "lan": [...], "all": [...]}``。
    """
    bind_host = (host or "").strip()
    bind_host = bind_host.strip("[]")
    lan_hosts: list[str] = []

    if bind_host in ("", "0.0.0.0", "::"):
        local = f"{scheme}://127.0.0.1:{port}"
        lan_hosts = list(
            dict.fromkeys(ip for ip in get_local_ipv4_addresses() if ip != "127.0.0.1")
        )
    elif bind_host in ("127.0.0.1", "localhost", "::1"):
        local = f"{scheme}://{_format_host(bind_host)}:{port}"
    else:
        local = f"{scheme}://{_format_host(bind_host)}:{port}"
        try:
            ip = ipaddress.ip_address(bind_host)
            if not ip.is_loopback:
                lan_hosts = [bind_host]
        except ValueError:
            # 主机名绑定：同时视为本机与局域网可访问
            lan_hosts = [bind_host]

    lan_urls = [f"{scheme}://{_format_host(ip)}:{port}" for ip in lan_hosts]
    all_urls = [local] + [url for url in lan_urls if url != local]
    return {"local": local, "lan": lan_urls, "all": all_urls}
