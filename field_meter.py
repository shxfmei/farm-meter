#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
田亩测量助手 (Field Meter)
1. 启动手机端 Web 测亩服务 (带局域网 IP 与终端二维码)
2. 计算 GPX / KML / CSV / GeoJSON 轨迹文件的田亩面积与周长
3. 纯 Python 标准库编写，无需复杂依赖即可运行
"""

import sys
import os
import math
import socket
import argparse
import json
import ssl
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from http.server import HTTPServer, SimpleHTTPRequestHandler

EARTH_RADIUS = 6378137.0  # WGS84 赤道半径 (米)
SQM_PER_MU = 666.6666666667  # 1 亩 = 666.667 平方米


def haversine(lat1, lon1, lat2, lon2):
    """计算两经纬度点间的大圆距离 (米)"""
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2.0) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2.0) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return EARTH_RADIUS * c


def calculate_polygon_area(coords):
    """
    球面多边形面积计算 (基于环积分公式，返回平方米)
    coords: [(lat, lon), (lat, lon), ...]
    """
    if len(coords) < 3:
        return 0.0

    total_area = 0.0
    n = len(coords)
    for i in range(n):
        j = (i + 1) % n
        p1 = coords[i]
        p2 = coords[j]
        lat1_rad = math.radians(p1[0])
        lat2_rad = math.radians(p2[0])
        lon_diff_rad = math.radians(p2[1] - p1[1])

        total_area += lon_diff_rad * (2 + math.sin(lat1_rad) + math.sin(lat2_rad))

    total_area = abs(total_area * EARTH_RADIUS * EARTH_RADIUS / 2.0)
    return total_area


def calculate_perimeter(coords, closed=True):
    """计算多边形周长 (米)"""
    if len(coords) < 2:
        return 0.0
    dist = 0.0
    for i in range(len(coords) - 1):
        dist += haversine(coords[i][0], coords[i][1], coords[i+1][0], coords[i+1][1])
    if closed and len(coords) >= 3:
        dist += haversine(coords[-1][0], coords[-1][1], coords[0][0], coords[0][1])
    return dist


def parse_gpx(file_path):
    """解析 GPX 文件中记录的轨迹点"""
    tree = ET.parse(file_path)
    root = tree.getroot()
    # 处理命名空间
    ns = {'gpx': root.tag.split('}')[0].strip('{')} if '}' in root.tag else {}

    coords = []
    # 查找 trkpt 或 wpt
    xpath_trk = './/gpx:trkpt' if ns else './/trkpt'
    for pt in root.findall(xpath_trk, ns):
        lat = float(pt.attrib['lat'])
        lon = float(pt.attrib['lon'])
        coords.append((lat, lon))

    if not coords:
        xpath_wpt = './/gpx:wpt' if ns else './/wpt'
        for pt in root.findall(xpath_wpt, ns):
            lat = float(pt.attrib['lat'])
            lon = float(pt.attrib['lon'])
            coords.append((lat, lon))

    return coords


def parse_kml(file_path):
    """解析 KML 文件"""
    tree = ET.parse(file_path)
    root = tree.getroot()
    coords = []
    for elem in root.iter():
        if elem.tag.endswith('coordinates'):
            raw = elem.text.strip()
            for line in raw.split():
                parts = line.split(',')
                if len(parts) >= 2:
                    lon = float(parts[0])
                    lat = float(parts[1])
                    coords.append((lat, lon))
            break
    return coords


def parse_geojson(file_path):
    """解析 GeoJSON 文件"""
    with open(file_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    coords = []
    features = data.get('features', [data]) if isinstance(data, dict) else []
    for feat in features:
        geom = feat.get('geometry', feat)
        gtype = geom.get('type')
        raw_coords = geom.get('coordinates', [])
        if gtype == 'Polygon' and raw_coords:
            ring = raw_coords[0]
            coords = [(p[1], p[0]) for p in ring]
            break
        elif gtype == 'LineString':
            coords = [(p[1], p[0]) for p in raw_coords]
            break
    return coords


def parse_csv(file_path):
    """解析 CSV 文件，自动识别包含 lat/latitude/纬度 与 lon/longitude/经度 的列"""
    coords = []
    with open(file_path, 'r', encoding='utf-8') as f:
        lines = [line.strip() for line in f if line.strip()]

    if not lines:
        return coords

    header = [h.strip().lower() for h in lines[0].split(',')]
    lat_idx, lon_idx = -1, -1

    for idx, col in enumerate(header):
        if col in ['lat', 'latitude', '纬度']:
            lat_idx = idx
        elif col in ['lon', 'lng', 'longitude', '经度']:
            lon_idx = idx

    start_row = 1 if (lat_idx != -1 and lon_idx != -1) else 0
    if lat_idx == -1 or lon_idx == -1:
        # 默认前两列为 lat, lon 或 lon, lat
        lat_idx, lon_idx = 0, 1

    for line in lines[start_row:]:
        parts = line.split(',')
        if len(parts) > max(lat_idx, lon_idx):
            try:
                coords.append((float(parts[lat_idx]), float(parts[lon_idx])))
            except ValueError:
                continue

    return coords


def get_local_ip():
    """获取本机局域网 IP"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # 并不实际发送数据
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip


def print_ascii_qr(data_url):
    """尝试输出简易二维码字符画 (如安装了 qrcode 库)"""
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(data_url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except ImportError:
        pass


def serve_mobile_app(port=8080, use_ssl=False):
    """启动本地 HTTP/HTTPS 服务，供同局域网手机浏览器直接访问"""
    current_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(current_dir)

    ip = get_local_ip()
    protocol = "https" if use_ssl else "http"
    url = f"{protocol}://{ip}:{port}/index.html"

    print("=" * 60)
    print("🌾 田亩测量助手 (手机走圈测亩 Web 服务已启动)")
    print("=" * 60)
    print(f"\n📱 请让手机与当前电脑连接【同一个 Wi-Fi 或手机热点】")
    print(f"👉 在手机浏览器中打开以下链接：\n")
    print(f"    \033[1;32m{url}\033[0m\n")

    print_ascii_qr(url)

    if use_ssl:
        print("💡 说明：首次在手机 Safari/Chrome 访问 HTTPS 时，页面会提示'不受信任证书'，")
        print("   点击【详细信息 / 高级】 -> 【继续访问】即可（HTTPS 用于解锁手机高精度 GPS 定位权限）。")
    else:
        print("💡 提示：如果手机端提示定位权限不可用（部分浏览器限制 HTTP 定位），")
        print("   可以使用命令：\033[1;33mpython field_meter.py --ssl\033[0m 启动安全 HTTPS 模式。")
    print("\n按 Ctrl + C 停止服务。\n" + "=" * 60)

    server = HTTPServer(('0.0.0.0', port), SimpleHTTPRequestHandler)

    if use_ssl:
        cert_dir = tempfile.gettempdir()
        cert_file = os.path.join(cert_dir, "field_meter_cert.pem")
        key_file = os.path.join(cert_dir, "field_meter_key.pem")

        if not os.path.exists(cert_file) or not os.path.exists(key_file):
            cmd = [
                'openssl', 'req', '-x509', '-newkey', 'rsa:2048',
                '-keyout', key_file, '-out', cert_file,
                '-days', '365', '-nodes',
                '-subj', '/CN=FieldMeter'
            ]
            try:
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            except Exception as e:
                print(f"⚠️ 生成 SSL 证书失败: {e}，将回退到 HTTP 模式。")
                use_ssl = False

        if use_ssl:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certfile=cert_file, keyfile=key_file)
            server.socket = context.wrap_socket(server.socket, server_side=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止。")


def analyze_file(file_path):
    """分析已有轨迹文件"""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == '.gpx':
        coords = parse_gpx(file_path)
    elif ext == '.kml':
        coords = parse_kml(file_path)
    elif ext in ['.json', '.geojson']:
        coords = parse_geojson(file_path)
    elif ext in ['.csv', '.txt']:
        coords = parse_csv(file_path)
    else:
        print(f"❌ 不支持的文件格式: {ext} (支持: .gpx, .kml, .geojson, .csv)")
        return

    if len(coords) < 3:
        print(f"❌ 解析到 {len(coords)} 个点，有效点少于 3 个，无法计算面积！")
        return

    area_sqm = calculate_polygon_area(coords)
    area_mu = area_sqm / SQM_PER_MU
    perimeter = calculate_perimeter(coords)

    whole_mu = int(area_mu)
    fen = int((area_mu - whole_mu) * 10)
    li = round(((area_mu - whole_mu) * 10 - fen) * 10)

    print("\n" + "=" * 50)
    print(f"🌾 田亩测量结果报告: {os.path.basename(file_path)}")
    print("=" * 50)
    print(f"📍 轨迹采集点数: {len(coords)} 个")
    print(f"📏 地块周长:     {perimeter:.1f} 米")
    print(f"📐 面积 (平方米): {area_sqm:.2f} ㎡")
    print(f"🌾 面积 (田亩数): \033[1;32m{area_mu:.3f} 亩\033[0m (约 {whole_mu} 亩 {fen} 分 {li} 厘)")
    print("=" * 50)


def main():
    parser = argparse.ArgumentParser(description="田亩测量助手 - GPS 手机走圈测亩工具")
    parser.add_argument("file", nargs="?", help="要分析的轨迹文件路径 (.gpx, .kml, .geojson, .csv)")
    parser.add_argument("--serve", action="store_true", help="启动手机端 Web 测亩服务")
    parser.add_argument("--ssl", action="store_true", help="启用 HTTPS 加密服务 (满足手机端高精度定位权限限制)")
    parser.add_argument("--port", type=int, default=8080, help="Web 服务端口 (默认 8080)")

    args = parser.parse_args()

    if args.serve or not args.file:
        serve_mobile_app(port=args.port, use_ssl=args.ssl)
    else:
        analyze_file(args.file)


if __name__ == "__main__":
    main()
