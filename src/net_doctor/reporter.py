import html
import math
import os
import time
import zipfile
from typing import Any, Dict, List
from xml.sax.saxutils import escape as xml_escape


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def generate_html_report(data: Dict[str, Any], analysis: Dict[str, Any], output_path: str = "wifi_report.html") -> str:
    """Генерация интерактивного автономного HTML-отчета с SVG-графиками и безопасным экранированием."""
    wifi = data.get("wifi", {})
    net = data.get("network", {})
    neighbors = data.get("neighbors", [])
    ports = data.get("router_ports", [])
    local_conns = data.get("local_conns", {})
    lan_devices = data.get("lan_devices", [])
    gw_health = data.get("gateway_health", {})
    ext_health = data.get("external_health", {})
    dns_res = data.get("dns_benchmark", [])
    bufferbloat = data.get("bufferbloat", {})
    mtu_info = data.get("mtu", {})
    net_profile = data.get("network_profile", {})
    spectrum = data.get("channel_spectrum", {})
    recs = analysis.get("recommendations", [])
    diags = analysis.get("diagnostics", [])
    score = analysis.get("score", 100)

    score_color = "#10b981" if score >= 80 else ("#f59e0b" if score >= 60 else "#ef4444")
    score_label = "Отлично" if score >= 80 else ("Требуется настройка" if score >= 60 else "Критическое состояние")

    # SVG круговой индикатор оценки
    radius = 42
    circumference = 2 * math.pi * radius
    dash_offset = circumference * (1 - max(0, min(100, score)) / 100.0)
    score_svg = f"""
    <svg width="110" height="110" viewBox="0 0 110 110">
        <circle cx="55" cy="55" r="{radius}" fill="none" stroke="#22304a" stroke-width="9" />
        <circle cx="55" cy="55" r="{radius}" fill="none" stroke="{score_color}" stroke-width="9"
                stroke-linecap="round" stroke-dasharray="{circumference:.1f}" stroke-dashoffset="{dash_offset:.1f}"
                transform="rotate(-90 55 55)" />
        <text x="55" y="53" text-anchor="middle" fill="#f8fafc" font-size="24" font-weight="800">{score}</text>
        <text x="55" y="72" text-anchor="middle" fill="{score_color}" font-size="10" font-weight="700">ИЗ 100</text>
    </svg>
    """

    # Карточки диагностики
    diags_html = ""
    for d in diags:
        st = d.get("status", "OK")
        badge_map = {
            "OK": ("background:#10b98122; color:#10b981; border:1px solid #10b98155;", "● В НОРМЕ"),
            "INFO": ("background:#38bdf822; color:#38bdf8; border:1px solid #38bdf855;", "ℹ ИНФО"),
            "WARNING": ("background:#f59e0b22; color:#f59e0b; border:1px solid #f59e0b55;", "▲ ВНИМАНИЕ"),
            "CRITICAL": ("background:#ef444422; color:#ef4444; border:1px solid #ef444455;", "✕ КРИТИЧНО"),
        }
        badge_style, badge_text = badge_map.get(st, badge_map["INFO"])
        group = "issue" if st in ("WARNING", "CRITICAL") else "ok"

        diags_html += f"""
        <div class="diag-card" data-status="{group}" style="background:#182338; border:1px solid #263552; border-radius:10px; padding:16px; margin-bottom:12px;">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                <span style="font-weight:700; color:#f8fafc; font-size:15px;">{_esc(d.get('title'))}</span>
                <span style="{badge_style} padding:3px 10px; border-radius:12px; font-size:11px; font-weight:700;">{badge_text}: {_esc(d.get('status_label'))}</span>
            </div>
            <div style="margin-top:8px; color:#38bdf8; font-size:13px; font-weight:600;">
                Замер: {_esc(d.get('detected_value'))}
            </div>
            <div style="margin-top:8px; color:#8fa3c0; font-size:12.5px; background:#0d1424; padding:10px 12px; border-radius:6px; border-left:3px solid #38bdf8;">
                <b>🔍 Как обнаружено:</b> {_esc(d.get('how_detected'))}<br>
                <b>⚡ Влияние на практике:</b> <span style="color:#cbd5e1;">{_esc(d.get('impact'))}</span>
            </div>
            <div style="margin-top:8px; color:#10b981; font-size:12.5px;">
                <b>🛠 Что делать:</b> {_esc(d.get('fix_summary'))}
            </div>
        </div>
        """

    # Рекомендации
    recs_cards_html = ""
    for r in recs:
        p_badge = {
            "CRITICAL": ("background:#ef444422; color:#ef4444; border:1px solid #ef444455;", "КРИТИЧНО"),
            "WARNING": ("background:#f59e0b22; color:#f59e0b; border:1px solid #f59e0b55;", "РЕКОМЕНДУЕТСЯ"),
            "INFO": ("background:#38bdf822; color:#38bdf8; border:1px solid #38bdf855;", "ОПТИМИЗАЦИЯ"),
        }.get(r.get("priority", "INFO"), ("background:#94a3b822; color:#94a3b8;", "ИНФО"))

        instructions = r.get("instructions", {})
        steps_block = ""
        for key, label, col in (
            ("router", "🌐 Инструкция для роутера:", "#38bdf8"),
            ("windows", "🪟 Инструкция для Windows:", "#10b981"),
            ("physical", "📡 Физические рекомендации:", "#f59e0b"),
        ):
            steps = instructions.get(key, [])
            if steps:
                lis = "".join(f"<li>{_esc(s)}</li>" for s in steps)
                steps_block += f"""
                <div style="margin-top:10px; background:#0d1424; padding:12px; border-radius:6px; border-left:3px solid {col};">
                    <div style="font-weight:600; color:{col}; font-size:13px; margin-bottom:6px;">{label}</div>
                    <ol style="margin:0; padding-left:20px; color:#cbd5e1; font-size:12.5px; line-height:1.6;">{lis}</ol>
                </div>
                """

        commands_block = ""
        if r.get("commands"):
            cmd_items = "".join(
                f"<code onclick=\"copyCmd(this)\" title=\"Нажмите, чтобы скопировать\" style='cursor:pointer; background:#0d1424; border:1px solid #263552; color:#38bdf8; padding:4px 9px; border-radius:5px; margin-right:8px; display:inline-block; font-size:11.5px; margin-top:4px;'>{_esc(c)}</code>"
                for c in r["commands"]
            )
            commands_block = f"<div style='margin-top:10px;'><b>Команды (клик — копировать):</b> {cmd_items}</div>"

        expected = (
            f"<div style='margin-top:6px; color:#10b981; font-size:12.5px; font-weight:600;'>🚀 Эффект: {_esc(r.get('expected_boost'))}</div>"
            if r.get("expected_boost")
            else ""
        )

        recs_cards_html += f"""
        <div style="background:#182338; border:1px solid #263552; border-radius:10px; padding:16px; margin-bottom:14px;">
            <div>
                <span style="{p_badge[0]} padding:3px 10px; border-radius:12px; font-size:11px; font-weight:700;">{p_badge[1]}</span>
                <span style="color:#8fa3c0; font-size:12px; margin-left:8px;">{_esc(r.get('category'))}</span>
                <h3 style="margin:8px 0 4px 0; color:#f8fafc; font-size:16px;">{_esc(r.get('title'))}</h3>
            </div>
            <p style="margin:4px 0; color:#cbd5e1; font-size:13px; line-height:1.5;">{_esc(r.get('summary'))}</p>
            {expected}
            {steps_block}
            {commands_block}
        </div>
        """

    # Таблица портов
    ports_rows = ""
    for p in ports:
        status_tag = "<span style='color:#10b981; font-weight:700;'>● Открыт</span>" if p["is_open"] else "<span style='color:#64748b;'>Закрыт</span>"
        ports_rows += f"""
        <tr style="border-bottom:1px solid #263552;">
            <td style="padding:8px 12px; font-weight:600; color:#f8fafc;">Порт {p['port']} ({_esc(p['service'])})</td>
            <td style="padding:8px 12px; color:#cbd5e1;">{_esc(p['description'])}</td>
            <td style="padding:8px 12px;">{status_tag}</td>
            <td style="padding:8px 12px; color:#8fa3c0; font-size:12px;">{_esc(p['tag'])}</td>
        </tr>
        """

    # Устройства LAN
    lan_rows = ""
    for dev in lan_devices:
        lan_rows += f"""
        <tr style="border-bottom:1px solid #263552;">
            <td style="padding:8px 12px; font-family:monospace; color:#38bdf8; font-weight:600;">{_esc(dev.get('ip'))}</td>
            <td style="padding:8px 12px; font-family:monospace; color:#cbd5e1;">{_esc(dev.get('mac'))}</td>
            <td style="padding:8px 12px; color:#f8fafc;">{_esc(dev.get('vendor'))}</td>
            <td style="padding:8px 12px; color:#10b981; font-size:12px;">{_esc(dev.get('role'))}</td>
        </tr>
        """

    # Таблица соседей
    neighbors_rows = ""
    for n in neighbors:
        neighbors_rows += f"""
        <tr style="border-bottom:1px solid #263552;">
            <td style="padding:8px 12px; font-weight:600; color:#f8fafc;">{_esc(n['ssid'])}</td>
            <td style="padding:8px 12px; font-family:monospace; color:#8fa3c0;">{_esc(n['bssid'])}</td>
            <td style="padding:8px 12px;"><span style="background:#263552; padding:2px 8px; border-radius:4px; font-size:12px; color:#f8fafc;">{_esc(n['band'])} (К {n['channel']})</span></td>
            <td style="padding:8px 12px; color:#38bdf8; font-weight:600;">{n['signal_percent']}% <span style="color:#64748b; font-size:11px;">({n['rssi_dbm']} dBm)</span></td>
            <td style="padding:8px 12px; color:#cbd5e1; font-size:12px;">{_esc(n['vendor'])}</td>
        </tr>
        """

    # SVG диаграмма DNS + строки таблицы
    valid_dns = [d["latency_ms"] for d in dns_res if d["latency_ms"] < 800]
    max_dns = max(40.0, max(valid_dns) if valid_dns else 60.0)
    dns_rows = ""
    for d in dns_res:
        is_fast = d.get("fastest", False)
        ms = d["latency_ms"]
        pct_w = 0 if ms >= 800 else min(100, int((ms / max_dns) * 100))
        bar_col = "#10b981" if is_fast else ("#38bdf8" if ms < 35 else "#f59e0b")
        fastest_tag = " <span style='background:#10b98122; color:#10b981; padding:2px 6px; border-radius:4px; font-size:11px; font-weight:700;'>ЛУЧШИЙ</span>" if is_fast else ""
        dns_rows += f"""
        <tr style="border-bottom:1px solid #263552;">
            <td style="padding:8px 12px; font-weight:600; color:#f8fafc;">{_esc(d['name'])}{fastest_tag}</td>
            <td style="padding:8px 12px; font-family:monospace; color:#8fa3c0;">{_esc(d['ip'])}</td>
            <td style="padding:8px 12px; width:220px;">
                <div style="background:#0d1424; border-radius:4px; height:10px; width:100%; overflow:hidden;">
                    <div style="background:{bar_col}; height:10px; width:{pct_w}%;"></div>
                </div>
            </td>
            <td style="padding:8px 12px; font-weight:700; color:{bar_col};">{ms} мс</td>
        </tr>
        """

    top_user_procs = local_conns.get("top_nat_processes", [])
    procs_rows = "".join(f"<li><b>{_esc(p[0])}</b>: {p[1]} внешн. NAT-сессий</li>" for p in top_user_procs) or "<li>Нет активных внешних соединений</li>"

    is_eth = wifi.get("is_ethernet", False)
    if is_eth:
        conn_header_title = "Текущее подключение: 🔌 Проводная сеть (Ethernet LAN)"
        link_boxes_html = f"""
            <div class="metric-box"><div class="m-lbl">Адаптер Ethernet</div><div class="m-val">🔌 {_esc(wifi.get('adapter_name', 'Ethernet'))}</div><div class="m-sub">{_esc(wifi.get('adapter_desc', ''))}</div></div>
            <div class="metric-box"><div class="m-lbl">Скорость линка и Профиль</div><div class="m-val" style="color:#38bdf8;">{_esc(wifi.get('link_speed_str', '1 Gbps'))} Full Duplex</div><div class="m-sub">Профиль Windows: {_esc(net_profile.get('category'))}</div></div>
            <div class="metric-box"><div class="m-lbl">Стабильность линии</div><div class="m-val" style="color:#10b981;">100% (Кабель)</div><div class="m-sub">Нулевая зависимость от радиоэфира</div></div>
            <div class="metric-box"><div class="m-lbl">Сетевые адреса</div><div class="m-val">Шлюз {_esc(net.get('gateway_ip', '-'))}</div><div class="m-sub">IP: {_esc(net.get('client_ip', '-'))}</div></div>
        """
    else:
        conn_header_title = f"Текущее подключение: 📡 Беспроводная сеть ({_esc(wifi.get('standard_name', 'Wi-Fi'))})"
        link_boxes_html = f"""
            <div class="metric-box"><div class="m-lbl">Сеть (SSID) и BSSID</div><div class="m-val">{_esc(wifi.get('ssid', 'Не подключено'))}</div><div class="m-sub">{_esc(wifi.get('bssid', '-'))} ({_esc(wifi.get('vendor', 'Роутер'))})</div></div>
            <div class="metric-box"><div class="m-lbl">Диапазон и Канал</div><div class="m-val" style="color:#38bdf8;">{_esc(wifi.get('band', '-'))} • Канал {wifi.get('channel', 0)}</div><div class="m-sub">Профиль: {_esc(net_profile.get('category'))} • Рекоменд. 5G канал: {spectrum.get('best_channel_5', 36)}</div></div>
            <div class="metric-box"><div class="m-lbl">Сигнал (RSSI)</div><div class="m-val" style="color:{score_color};">{wifi.get('signal_percent', 0)}% <span style="font-size:13px; color:#8fa3c0;">({wifi.get('rssi_dbm', -100)} dBm)</span></div><div class="m-sub">{_esc(wifi.get('adapter_desc', ''))}</div></div>
            <div class="metric-box"><div class="m-lbl">Скорость линка и Адреса</div><div class="m-val">{wifi.get('rx_rate_mbps', 0)} / {wifi.get('tx_rate_mbps', 0)} Мбит/с</div><div class="m-sub">Шлюз {_esc(net.get('gateway_ip', '-'))} • IP {_esc(net.get('client_ip', '-'))}</div></div>
        """

    wan_text = f"{ext_health.get('avg_ms', 0)} мс (потери {ext_health.get('loss_percent', 0)}%)" if ext_health.get("reachable") else "Нет ICMP-ответа"
    bb_text = (
        f"↓ {bufferbloat.get('download_mbps', 0)} / ↑ {bufferbloat.get('upload_mbps', 0)} Мбит/с • "
        f"Bufferbloat {bufferbloat.get('grade', '—')} (↓ +{bufferbloat.get('download_delta_ms', 0)} / ↑ +{bufferbloat.get('upload_delta_ms', 0)} мс)"
        if bufferbloat.get("tested")
        else "Speedtest / Bufferbloat не запускался"
    )

    html_content = f"""<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Wi-Fi &amp; LAN Doctor v2.0: {_esc(wifi.get('ssid', 'Отчёт сети'))}</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background:#090e1a; color:#f8fafc; margin:0; padding:24px; line-height:1.5; }}
        .container {{ max-width:1120px; margin:0 auto; }}
        .card {{ background:#131c31; border:1px solid #263552; border-radius:12px; padding:20px; margin-bottom:18px; }}
        .grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(240px, 1fr)); gap:14px; }}
        .metric-box {{ background:#0d1424; border:1px solid #263552; padding:14px; border-radius:9px; }}
        .m-lbl {{ color:#8fa3c0; font-size:12px; }}
        .m-val {{ font-size:17px; font-weight:700; margin-top:2px; }}
        .m-sub {{ color:#64748b; font-size:11.5px; margin-top:3px; }}
        table {{ width:100%; border-collapse:collapse; text-align:left; font-size:13px; }}
        th {{ background:#0d1424; padding:10px 12px; color:#8fa3c0; font-weight:600; border-bottom:2px solid #263552; }}
        .filter-btn {{ background:#182338; color:#cbd5e1; border:1px solid #263552; padding:6px 12px; border-radius:6px; cursor:pointer; font-size:12px; font-weight:600; margin-right:6px; }}
        .filter-btn.active {{ background:#2563eb; color:#fff; border-color:#38bdf8; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="card" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:16px;">
            <div>
                <h1 style="margin:0; font-size:24px; color:#38bdf8;">📡 Wi-Fi &amp; LAN Doctor Optimizer v2.0</h1>
                <p style="margin:4px 0 0 0; color:#8fa3c0; font-size:14px;">Комплексный аудит сети, радиоэфира, WAN-магистрали и безопасности</p>
                <div style="margin-top:8px; font-size:12px; color:#64748b;">Дата аудита: {_esc(data.get('timestamp', time.strftime('%Y-%m-%d %H:%M:%S')))} • Время замера: {data.get('scan_duration_sec', 0)} сек</div>
            </div>
            <div style="display:flex; align-items:center; gap:14px;">
                <div style="text-align:right;">
                    <div style="font-weight:700; color:{score_color}; font-size:15px;">{_esc(score_label)}</div>
                    <div style="color:#8fa3c0; font-size:12px;">Проблем: {analysis.get('total_issues', 0)}</div>
                </div>
                {score_svg}
            </div>
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">{conn_header_title}</h2>
            <div class="grid-2">{link_boxes_html}</div>
        </div>

        <div class="card">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; border-bottom:1px solid #263552; padding-bottom:10px; margin-bottom:14px;">
                <h2 style="margin:0; font-size:17px;">🩺 Диагностическая карта ({len(diags)})</h2>
                <div>
                    <button class="filter-btn active" onclick="filterDiag('all', this)">Все</button>
                    <button class="filter-btn" onclick="filterDiag('issue', this)">Требуют внимания</button>
                    <button class="filter-btn" onclick="filterDiag('ok', this)">В норме</button>
                </div>
            </div>
            {diags_html}
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">💡 Рекомендации ({len(recs)})</h2>
            {recs_cards_html or "<p style='color:#10b981;'>Замечаний не найдено. Ваша сеть настроена идеально!</p>"}
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">⚡ Стабильность: LAN vs WAN и Bufferbloat</h2>
            <div class="grid-2">
                <div class="metric-box">
                    <div class="m-lbl">Роутер LAN ({_esc(net.get('gateway_ip'))})</div>
                    <div class="m-val">{gw_health.get('avg_ms', 0)} мс (мин {gw_health.get('min_ms', 0)}, макс {gw_health.get('max_ms', 0)})</div>
                    <div class="m-sub" style="color:#38bdf8;">Джиттер: {gw_health.get('jitter_ms', 0)} мс • Потери: {gw_health.get('packet_loss_percent', 0)}%</div>
                </div>
                <div class="metric-box">
                    <div class="m-lbl">Интернет провайдера (WAN 1.1.1.1)</div>
                    <div class="m-val">{_esc(wan_text)}</div>
                    <div class="m-sub">{_esc(bb_text)} • MTU {mtu_info.get('optimal_mtu', 1500)}</div>
                </div>
            </div>
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">🌐 Бенчмарк DNS серверов</h2>
            <div style="overflow-x:auto;">
                <table><thead><tr><th>Резолвер</th><th>IP</th><th>Шкала скорости</th><th>Задержка</th></tr></thead><tbody>{dns_rows}</tbody></table>
            </div>
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">🔌 Порты роутера, NAT и Устройства LAN ({len(lan_devices)})</h2>
            <div class="grid-2">
                <div style="overflow-x:auto;">
                    <table><thead><tr><th>Порт</th><th>Назначение</th><th>Статус</th><th>Тег</th></tr></thead><tbody>{ports_rows}</tbody></table>
                </div>
                <div style="overflow-x:auto;">
                    <table><thead><tr><th>IP</th><th>MAC</th><th>Вендор</th><th>Роль</th></tr></thead><tbody>{lan_rows}</tbody></table>
                </div>
            </div>
            <div style="margin-top:14px; background:#0d1424; padding:12px; border-radius:8px; border:1px solid #263552;">
                <div style="font-weight:600; font-size:13px; color:#38bdf8;">Внешние NAT-соединения: {local_conns.get('external_nat_connections', 0)} (всего сокетов ПК: {local_conns.get('total_active_connections', 0)})</div>
                <ul style="margin:6px 0 0 0; padding-left:20px; font-size:12.5px; color:#cbd5e1;">{procs_rows}</ul>
            </div>
        </div>

        <div class="card">
            <h2 style="margin-top:0; font-size:17px; border-bottom:1px solid #263552; padding-bottom:10px;">📡 Окружающие Wi-Fi сети ({len(neighbors)})</h2>
            <div style="overflow-x:auto;">
                <table><thead><tr><th>SSID</th><th>BSSID</th><th>Диапазон / Канал</th><th>Сигнал</th><th>Производитель</th></tr></thead><tbody>{neighbors_rows or "<tr><td colspan='5' style='padding:12px; color:#8fa3c0;'>Сети не обнаружены (проводной режим или отключена служба геолокации Windows).</td></tr>"}</tbody></table>
            </div>
        </div>
    </div>
    <script>
        function filterDiag(kind, btn) {{
            document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            document.querySelectorAll('.diag-card').forEach(c => {{
                c.style.display = (kind === 'all' || c.dataset.status === kind) ? 'block' : 'none';
            }});
        }}
        function copyCmd(el) {{
            navigator.clipboard && navigator.clipboard.writeText(el.innerText);
            const old = el.style.borderColor;
            el.style.borderColor = '#10b981';
            setTimeout(() => el.style.borderColor = old, 700);
        }}
    </script>
</body>
</html>"""
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    return output_path


def _w_para(text: str, bold: bool = False, size_half_pt: int = 22, color: str = "1E293B", space_after: int = 120, heading: bool = False) -> str:
    b_tag = "<w:b/>" if bold or heading else ""
    col_tag = f'<w:color w:val="{color}"/>'
    sz_tag = f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>'
    p_style = '<w:pStyle w:val="Heading1"/>' if heading else ""
    return (
        f"<w:p><w:pPr>{p_style}<w:spacing w:after=\"{space_after}\"/></w:pPr>"
        f"<w:r><w:rPr>{b_tag}{col_tag}{sz_tag}</w:rPr>"
        f"<w:t xml:space=\"preserve\">{xml_escape(str(text))}</w:t></w:r></w:p>"
    )


def _w_table(headers: List[str], rows: List[List[str]]) -> str:
    def _cell(val: str, is_hdr: bool = False) -> str:
        shd = '<w:shd w:val="clear" w:color="auto" w:fill="0F172A"/>' if is_hdr else '<w:shd w:val="clear" w:color="auto" w:fill="F8FAFC"/>'
        color = "FFFFFF" if is_hdr else "1E293B"
        b_tag = "<w:b/>" if is_hdr else ""
        return (
            f"<w:tc><w:tcPr>{shd}"
            f"<w:tcMar><w:top w:w=\"90\" w:type=\"dxa\"/><w:bottom w:w=\"90\" w:type=\"dxa\"/>"
            f"<w:left w:w=\"120\" w:type=\"dxa\"/><w:right w:w=\"120\" w:type=\"dxa\"/></w:tcMar></w:tcPr>"
            f"<w:p><w:pPr><w:spacing w:after=\"20\"/></w:pPr>"
            f"<w:r><w:rPr>{b_tag}<w:color w:val=\"{color}\"/><w:sz w:val=\"19\"/><w:szCs w:val=\"19\"/></w:rPr>"
            f"<w:t xml:space=\"preserve\">{xml_escape(str(val))}</w:t></w:r></w:p></w:tc>"
        )

    hdr_xml = "<w:tr>" + "".join(_cell(h, True) for h in headers) + "</w:tr>"
    rows_xml = "".join("<w:tr>" + "".join(_cell(c, False) for c in row) + "</w:tr>" for row in rows)
    borders = (
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        '</w:tblBorders>'
    )
    return f'<w:tbl><w:tblPr><w:tblW w:w="9500" w:type="dxa"/>{borders}</w:tblPr>{hdr_xml}{rows_xml}</w:tbl>'


def generate_docx_report(data: Dict[str, Any], analysis: Dict[str, Any], output_path: str = "wifi_report.docx") -> str:
    """Автономная генерация валидного отчета Microsoft Word (.docx) с краткой сводкой, таблицами и рекомендациями."""
    wifi = data.get("wifi", {})
    net = data.get("network", {})
    gw_health = data.get("gateway_health", {})
    ext_health = data.get("external_health", {})
    bb = data.get("bufferbloat", {})
    mtu = data.get("mtu", {})
    net_profile = data.get("network_profile", {})
    dns_res = data.get("dns_benchmark", [])
    lan_devices = data.get("lan_devices", [])
    neighbors = data.get("neighbors", [])
    diags = analysis.get("diagnostics", [])
    recs = analysis.get("recommendations", [])
    score = analysis.get("score", 100)

    body_parts: List[str] = []
    # 1. Краткое резюме в начале документа
    body_parts.append(_w_para("Wi-Fi & LAN Doctor Optimizer — Отчёт аудита сети", bold=True, size_half_pt=34, color="0F172A", space_after=80))
    body_parts.append(
        _w_para(
            f"Дата: {data.get('timestamp', time.strftime('%Y-%m-%d %H:%M:%S'))}  •  "
            f"Итоговая оценка сети: {score}/100  •  Выявлено проблем: {analysis.get('total_issues', 0)}",
            bold=True,
            size_half_pt=22,
            color="0284C7",
            space_after=180,
        )
    )

    # 2. Сводка параметров
    body_parts.append(_w_para("1. Ключевые параметры подключения", size_half_pt=26, color="0F172A", heading=True, space_after=100))
    summary_rows = [
        ["Подключение / Сеть", f"{wifi.get('connection_type', 'Wi-Fi')} — {wifi.get('ssid', '')} ({wifi.get('standard_name', '')})"],
        ["Адаптер", f"{wifi.get('adapter_desc', '')} [{wifi.get('adapter_name', '')}]"],
        ["Сигнал / Линк", f"{wifi.get('signal_percent', 0)}% ({wifi.get('rssi_dbm', 0)} dBm) • Rx {wifi.get('rx_rate_mbps', 0)} / Tx {wifi.get('tx_rate_mbps', 0)} Мбит/с"],
        ["Шлюз и IP", f"Шлюз: {net.get('gateway_ip', '-')} • IP ПК: {net.get('client_ip', '-')} • Профиль: {net_profile.get('category', 'Unknown')}"],
        ["Пинг до роутера (LAN)", f"{gw_health.get('avg_ms', 0)} мс (джиттер {gw_health.get('jitter_ms', 0)} мс, потери {gw_health.get('packet_loss_percent', 0)}%)"],
        ["Интернет (WAN 1.1.1.1)", f"{ext_health.get('avg_ms', 0)} мс (потери {ext_health.get('loss_percent', 0)}%)" if ext_health.get("reachable") else "Нет ICMP-ответа"],
        ["Bufferbloat и Speedtest", f"↓ {bb.get('download_mbps', 0)} / ↑ {bb.get('upload_mbps', 0)} Мбит/с • {bb.get('grade', '—')} (+{bb.get('delta_ms', 0)} мс) • MTU {mtu.get('optimal_mtu', 1500)}" if bb.get("tested") else f"Не тестировался • MTU {mtu.get('optimal_mtu', 1500)}"],
    ]
    body_parts.append(_w_table(["Параметр", "Измеренное значение"], summary_rows))
    body_parts.append(_w_para("", space_after=120))

    # 3. Диагностическая карта
    body_parts.append(_w_para("2. Диагностическая карта проверок", size_half_pt=26, color="0F172A", heading=True, space_after=100))
    diag_rows = [
        [d.get("title", ""), d.get("status", "OK"), d.get("detected_value", ""), d.get("fix_summary", "")]
        for d in diags
    ]
    body_parts.append(_w_table(["Проверка", "Статус", "Замер", "Рекомендация"], diag_rows))
    body_parts.append(_w_para("", space_after=120))

    # 4. Рекомендации
    body_parts.append(_w_para("3. Персональные рекомендации", size_half_pt=26, color="0F172A", heading=True, space_after=100))
    if not recs:
        body_parts.append(_w_para("Замечаний не обнаружено — сеть работает в оптимальном режиме.", color="059669"))
    else:
        for idx, r in enumerate(recs, 1):
            body_parts.append(_w_para(f"{idx}. [{r.get('priority')}] {r.get('title')}", bold=True, size_half_pt=22, color="0F172A", space_after=40))
            body_parts.append(_w_para(r.get("summary", ""), size_half_pt=20, color="334155", space_after=80))

    # 5. DNS и локальные устройства
    if dns_res:
        body_parts.append(_w_para("4. Скорость DNS и устройства локальной сети", size_half_pt=26, color="0F172A", heading=True, space_after=100))
        dns_rows = [[d["name"], d["ip"], f"{d['latency_ms']} мс", "Лучший" if d.get("fastest") else "-"] for d in dns_res]
        body_parts.append(_w_table(["DNS Резолвер", "IP адрес", "Задержка", "Статус"], dns_rows))
        body_parts.append(_w_para("", space_after=100))

    if lan_devices:
        lan_rows = [[dev.get("ip", ""), dev.get("mac", ""), dev.get("vendor", ""), dev.get("role", "")] for dev in lan_devices]
        body_parts.append(_w_table(["IP в LAN", "MAC адрес", "Производитель", "Роль"], lan_rows))
        body_parts.append(_w_para("", space_after=100))

    if neighbors:
        body_parts.append(_w_para("5. Окружающие Wi-Fi сети", size_half_pt=26, color="0F172A", heading=True, space_after=100))
        n_rows = [[n["ssid"], n["bssid"], f"{n['band']} (К {n['channel']})", f"{n['signal_percent']}% ({n['rssi_dbm']} dBm)", n["vendor"]] for n in neighbors]
        body_parts.append(_w_table(["SSID", "BSSID", "Диапазон / Канал", "Сигнал", "Вендор"], n_rows))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(body_parts)}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="900" w:right="900" w:bottom="900" w:left="900"/></w:sectPr></w:body>'
        '</w:document>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
        '<w:rPr><w:rFonts w:ascii="Segoe UI" w:hAnsi="Segoe UI" w:cs="Segoe UI"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        '<w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>'
        '</w:styles>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '</Types>'
    )

    rels_root_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>'
    )

    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_root_xml)
        zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)

    return output_path
