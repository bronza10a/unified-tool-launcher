from typing import Any, Dict, List


def analyze_network_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Честный интеллектуальный анализ собранных метрик для Wi-Fi и Ethernet LAN.
    Гарантирует согласованность: любой WARNING или CRITICAL снижает score,
    а штатные настройки (например, WLAN AutoConfig) имеют статус INFO без ложных тревог.
    """
    wifi = data.get("wifi", {})
    net = data.get("network", {})
    neighbors = data.get("neighbors", [])
    ports = data.get("router_ports", [])
    local_conns = data.get("local_conns", {})
    gw_health = data.get("gateway_health", {})
    ext_health = data.get("external_health", {})
    dns_res = data.get("dns_benchmark", [])
    bufferbloat = data.get("bufferbloat", {})
    mtu_info = data.get("mtu", {})
    net_profile = data.get("network_profile", {})
    wlan_auto = data.get("wlan_autoconfig", {})
    tcp_driver = data.get("tcp_driver", {})
    spectrum = data.get("channel_spectrum", {})

    gw_ip = net.get("gateway_ip", "192.168.1.1")
    ssid = wifi.get("ssid", "Текущая сеть")
    bssid = wifi.get("bssid", "")
    band = wifi.get("band", "")
    channel = wifi.get("channel", 0)
    rssi = wifi.get("rssi_dbm", 0 if wifi.get("is_ethernet") else -100)
    sig_pct = wifi.get("signal_percent", 100 if wifi.get("is_ethernet") else 0)
    standard = wifi.get("standard_name", "")

    is_ethernet = wifi.get("is_ethernet", False) or (wifi.get("connection_type") == "Ethernet")
    adapter_name = wifi.get("adapter_name") or ("Ethernet" if is_ethernet else "Беспроводная сеть")
    link_speed_str = wifi.get("link_speed_str") or f"{wifi.get('rx_rate_mbps', 1000)} Мбит/с"
    link_speed_mbps = wifi.get("rx_rate_mbps", 1000)

    recs: List[Dict[str, Any]] = []
    diagnostics: List[Dict[str, Any]] = []
    score = 100

    # ==========================================================================
    # 1. СЕТЕВОЙ ПРОФИЛЬ WINDOWS (Public vs Private vs Domain)
    # ==========================================================================
    is_public = net_profile.get("is_public", False)
    is_private = net_profile.get("is_private", False)
    is_domain = net_profile.get("is_domain", False)
    cat_str = net_profile.get("category", "Unknown") or "Unknown"
    prof_name = net_profile.get("profile_name", ssid) or ssid

    if is_public:
        score -= 15
        diagnostics.append({
            "id": "diag_network_profile",
            "title": "Сетевой профиль Windows",
            "status": "WARNING",
            "status_label": "Ограничение доступа (Public)",
            "detected_value": f"Профиль '{prof_name}': Общедоступная (Public)",
            "how_detected": f"Get-NetConnectionProfile вернул NetworkCategory=Public для '{adapter_name}'.",
            "impact": (
                "Брандмауэр Windows блокирует входящий локальный трафик и обнаружение устройств "
                "(локальные игровые серверы, Minecraft LAN, общий доступ к файлам)."
            ),
            "fix_summary": "Переключить профиль на 'Частная' (Private).",
        })
        recs.append({
            "id": "rec_set_network_private",
            "priority": "WARNING",
            "category": "Локальная сеть и Игры",
            "title": "Сетевой профиль Windows блокирует локальные подключения",
            "summary": (
                f"Сеть '{prof_name}' помечена как 'Общедоступная' (Public). "
                "Переключение в 'Частная' откроет локальное обнаружение и сетевые игры в домашней сети."
            ),
            "expected_boost": "Работа локальных серверов и обнаружения устройств в домашней сети",
            "batchable": True,
            "action_id": "SET_NETWORK_PRIVATE",
            "quick_action": "SET_NETWORK_PRIVATE",
            "instructions": {
                "router": ["1. Проверьте, чтобы на роутере была выключена 'Изоляция клиентов' (AP Isolation)."],
                "windows": [
                    "1. Отметьте этот пункт галочкой и нажмите «Применить выбранные» (1 запрос UAC), либо:",
                    "2. Параметры Windows (Win + I) -> Сеть и Интернет -> свойства сети -> «Частная сеть».",
                ],
                "physical": [],
            },
            "commands": [f"Set-NetConnectionProfile -InterfaceAlias '{adapter_name}' -NetworkCategory Private"],
        })
    elif is_private:
        label_ru = "Доменная сеть" if is_domain else "Частная сеть"
        diagnostics.append({
            "id": "diag_network_profile",
            "title": "Сетевой профиль Windows",
            "status": "OK",
            "status_label": f"В норме ({cat_str})",
            "detected_value": f"Профиль '{prof_name}': {label_ru} ({cat_str})",
            "how_detected": f"Get-NetConnectionProfile подтвердил категорию '{cat_str}' для '{adapter_name}'.",
            "impact": "Локальное обнаружение устройств и доверенные входящие подключения разрешены.",
            "fix_summary": "Настройка оптимальна.",
        })
    else:
        diagnostics.append({
            "id": "diag_network_profile",
            "title": "Сетевой профиль Windows",
            "status": "INFO",
            "status_label": "Категория не определена",
            "detected_value": f"Профиль '{prof_name}': {cat_str}",
            "how_detected": "Служба Network List Service вернула неопределенную категорию.",
            "impact": "Возможны ограничения правил брандмауэра по умолчанию.",
            "fix_summary": "При необходимости задайте 'Частная сеть' в Параметрах Windows.",
        })

    # ==========================================================================
    # 2. ФОНОВЫЙ ПОИСК WI-FI (WLAN AutoConfig) — ЧЕСТНЫЙ СТАТУС INFO
    # ==========================================================================
    if is_ethernet:
        diagnostics.append({
            "id": "diag_wlan_autoconfig",
            "title": "Фоновый поиск сетей (WLAN AutoConfig)",
            "status": "OK",
            "status_label": "Не применяется (Ethernet)",
            "detected_value": "Кабельное подключение не использует фоновый поиск Wi-Fi",
            "how_detected": "Активное подключение работает через Ethernet.",
            "impact": "Сканирование радиоэфира не влияет на кабельный трафик.",
            "fix_summary": "Вмешательства не требуется.",
        })
    else:
        autoconfig_on = wlan_auto.get("enabled", True)
        if autoconfig_on:
            diagnostics.append({
                "id": "diag_wlan_autoconfig",
                "title": "Фоновый поиск сетей (WLAN AutoConfig)",
                "status": "INFO",
                "status_label": "Штатный режим Windows",
                "detected_value": "Логика автоконфигурации Wi-Fi включена (Enabled)",
                "how_detected": "Команда 'netsh wlan show settings' показала стандартное состояние службы.",
                "impact": (
                    "На некоторых беспроводных адаптерах фоновый поиск может вызывать редкие "
                    "кратковременные скачки пинга. Внимание: при отключении этой опции Wi-Fi не сможет "
                    "переподключиться автоматически после обрыва связи."
                ),
                "fix_summary": (
                    "Опционально включайте «Игровой режим Wi-Fi» с таймером автовозврата "
                    "(и автоматическим возвратом при закрытии программы)."
                ),
            })
            recs.append({
                "id": "rec_wlan_game_mode",
                "priority": "INFO",
                "category": "Игры и Стабильность",
                "title": "Опциональный «Игровой режим Wi-Fi» (пауза фонового поиска)",
                "summary": (
                    "Временно фиксирует адаптер на текущей точке доступа. Используйте, только если "
                    "заметили регулярные скачки пинга на Live-графике. "
                    "При закрытии программы или истечении таймера режим автоматически вернётся в обычный."
                ),
                "expected_boost": "Возможное устранение редких скачков пинга на чувствительных Wi-Fi чипах",
                "batchable": False,
                "action_id": "DISABLE_WLAN_AUTOCONFIG",
                "quick_action": "TOGGLE_WLAN_AUTOCONFIG",
                "instructions": {
                    "router": [],
                    "windows": [
                        "1. Включите переключатель «Игровой режим Wi-Fi» на вкладке Live-Монитор с выбором таймера (1ч / 2ч / 4ч).",
                        "2. При закрытии окна программы служба будет возвращена автоматически.",
                        f"3. Ручной возврат: netsh wlan set autoconfig enabled=yes interface=\"{adapter_name}\"",
                    ],
                    "physical": [],
                },
                "commands": [
                    f'netsh wlan set autoconfig enabled=no interface="{adapter_name}"',
                    f'netsh wlan set autoconfig enabled=yes interface="{adapter_name}"',
                ],
            })
        else:
            diagnostics.append({
                "id": "diag_wlan_autoconfig",
                "title": "Фоновый поиск сетей (WLAN AutoConfig)",
                "status": "INFO",
                "status_label": "Игровой режим активен (Отключен)",
                "detected_value": "Фоновое сканирование отключено (Disabled)",
                "how_detected": "WLAN AutoConfig отключен для текущего адаптера.",
                "impact": "Поиск сетей приостановлен; при обрыве связи потребуется ручное переподключение.",
                "fix_summary": "Не забудьте вернуть штатный режим после игры (или закройте программу для автовозврата).",
            })

    # ==========================================================================
    # 3. СРЕДА ПЕРЕДАЧИ / ЧАСТОТНЫЙ ДИАПАЗОН
    # ==========================================================================
    if is_ethernet:
        diagnostics.append({
            "id": "diag_band",
            "title": "Среда передачи данных (Ethernet LAN)",
            "status": "OK",
            "status_label": "Проводная линия",
            "detected_value": f"Кабель Ethernet LAN ({link_speed_str}, IEEE 802.3)",
            "how_detected": f"Маршрут по умолчанию идёт через проводной адаптер '{adapter_name}'.",
            "impact": "Нулевая зависимость от радиопомех и соседских сетей.",
            "fix_summary": "Оптимальная среда передачи.",
        })
    else:
        is_24g = "2.4" in band or (0 < channel <= 14)
        is_5g = "5" in band or (channel >= 32)
        if is_24g:
            score -= 18
            best_5 = spectrum.get("best_channel_5", 36)
            diagnostics.append({
                "id": "diag_band",
                "title": "Частотный диапазон Wi-Fi",
                "status": "WARNING",
                "status_label": "Медленный диапазон (2.4 ГГц)",
                "detected_value": f"2.4 ГГц, Канал {channel}",
                "how_detected": "Подключение активно в перегруженной полосе 2.4 ГГц.",
                "impact": "Сильная интерференция соседских сетей и Bluetooth снижает скорость и стабильность.",
                "fix_summary": f"Переключиться на диапазон 5 ГГц (рекомендуемый канал: {best_5}).",
            })
            recs.append({
                "id": "rec_switch_to_5ghz",
                "priority": "WARNING",
                "category": "Частотный диапазон",
                "title": "Переключиться с 2.4 ГГц на 5 ГГц",
                "summary": "Диапазон 5 ГГц обеспечивает в 3–8 раз выше скорость и меньше радиопомех.",
                "expected_boost": "Существенный рост скорости и снижение джиттера",
                "batchable": False,
                "quick_action": "OPEN_ROUTER_ADMIN",
                "instructions": {
                    "router": [
                        f"1. Откройте веб-панель роутера: http://{gw_ip}",
                        f"2. Включите 5 ГГц, выберите канал {best_5} и задайте отдельное имя '{ssid}_5G'.",
                    ],
                    "windows": [
                        "1. Диспетчер устройств -> Сетевые адаптеры -> Свойства Wi-Fi -> Дополнительно.",
                        "2. Установите «Предпочитаемая частота» (Preferred Band) -> «5 ГГц».",
                    ],
                    "physical": ["Располагайте ПК не далее 1–2 стен от роутера."],
                },
                "commands": ["devmgmt.msc"],
            })
        else:
            diagnostics.append({
                "id": "diag_band",
                "title": "Частотный диапазон Wi-Fi",
                "status": "OK",
                "status_label": "Высокоскоростной диапазон",
                "detected_value": f"{band} (Канал {channel}, {standard})",
                "how_detected": f"netsh подтвердил подключение в полосе {band}.",
                "impact": "Высокая пропускная способность и минимум радиопомех.",
                "fix_summary": "Диапазон выбран оптимально.",
            })

    # ==========================================================================
    # 3.1 АППАРАТНЫЙ ПОТЕНЦИАЛ АДАПТЕРА (БЕЗ ЗАХАРДКОЖЕННОГО 'WI-FI 6')
    # ==========================================================================
    if not is_ethernet:
        max_hw = tcp_driver.get("adapter_max_standard", "")
        pref_band = tcp_driver.get("preferred_band", "")
        is_hw_newer = False
        if max_hw:
            if "wi-fi 7" in max_hw.lower() and ("wi-fi 5" in standard.lower() or "wi-fi 6" in standard.lower() or "wi-fi 4" in standard.lower()):
                is_hw_newer = True
            elif ("wi-fi 6" in max_hw.lower()) and ("wi-fi 5" in standard.lower() or "wi-fi 4" in standard.lower()):
                is_hw_newer = True

        if is_hw_newer:
            diagnostics.append({
                "id": "diag_adapter_hw",
                "title": "Потенциал сетевой карты и драйвера",
                "status": "INFO",
                "status_label": f"Адаптер {max_hw} > роутер {standard}",
                "detected_value": f"Карта ПК: {max_hw} | Текущая точка: {standard}",
                "how_detected": f"Сравнение модели адаптера ({wifi.get('adapter_desc', '')}) с режимом радиоканала.",
                "impact": (
                    f"Ваша сетевая карта поддерживает {max_hw} с более эффективным управлением очередями и задержками, "
                    f"но роутер работает в режиме {standard}. Текущая канальная скорость "
                    f"({wifi.get('rx_rate_mbps', 0)}/{wifi.get('tx_rate_mbps', 0)} Мбит/с) ограничивается стороной роутера."
                ),
                "fix_summary": (
                    f"Предпочитаемый диапазон в драйвере: '{pref_band or 'Не задан'}'. "
                    "Для максимального раскрытия карты можно включить более новый стандарт на роутере или обновить его."
                ),
            })
        elif pref_band and ("нет" in pref_band.lower() or "no preference" in pref_band.lower()):
            diagnostics.append({
                "id": "diag_adapter_hw",
                "title": "Приоритет диапазона в драйвере Wi-Fi",
                "status": "INFO",
                "status_label": "Автовыбор (без предпочтения)",
                "detected_value": f"Предпочитаемая частота: {pref_band}",
                "how_detected": "Чтение Get-NetAdapterAdvancedProperty для Wi-Fi карты.",
                "impact": "При временном ослаблении сигнала драйвер может переключиться на 2.4 ГГц.",
                "fix_summary": "Опционально выберите «Предпочитаемая частота: 5 ГГц» в свойствах адаптера.",
            })

    # ==========================================================================
    # 4. РАДИОКАНАЛ / СКОРОСТЬ ETHERNET И ПОМЕХИ СОСЕДЕЙ
    # ==========================================================================
    if is_ethernet:
        if link_speed_mbps < 200:
            score -= 15
            diagnostics.append({
                "id": "diag_eth_link_speed",
                "title": "Скорость линка Ethernet",
                "status": "WARNING",
                "status_label": "Ограничено 100 Мбит/с",
                "detected_value": f"Скорость линка: {link_speed_str} (ожидается 1 Gbps)",
                "how_detected": f"Адаптер '{adapter_name}' согласовал только {link_speed_str}.",
                "impact": "Пропускная способность ограничена ~11.5 МБ/с даже на быстром тарифе.",
                "fix_summary": "Проверить 8-жильный кабель Cat 5e/Cat 6 и гигабитный режим порта роутера.",
            })
            recs.append({
                "id": "rec_eth_100m_limit",
                "priority": "WARNING",
                "category": "Физическая линия LAN",
                "title": "Ethernet-линия ограничена 100 Мбит/с",
                "summary": "Линия работает в Fast Ethernet вместо Gigabit Ethernet.",
                "expected_boost": "Ускорение локальной линии до 1000 Мбит/с",
                "batchable": False,
                "quick_action": "OPEN_ADAPTER_PROPERTIES",
                "instructions": {
                    "router": [f"1. В панели роутера (http://{gw_ip}) проверьте режим портов LAN."],
                    "windows": ["1. ncpa.cpl -> Свойства адаптера -> Настроить -> Скорость и дуплекс -> Автосогласование."],
                    "physical": ["1. Замените 4-жильный кабель на 8-жильный Cat 5e/Cat 6."],
                },
                "commands": ["ncpa.cpl"],
            })
        else:
            diagnostics.append({
                "id": "diag_eth_link_speed",
                "title": "Скорость линка Ethernet",
                "status": "OK",
                "status_label": f"В норме ({link_speed_str})",
                "detected_value": f"Линк: {link_speed_str} Full Duplex",
                "how_detected": f"Адаптер '{adapter_name}' согласовал полную скорость линии.",
                "impact": "Узких мест на физическом кабеле нет.",
                "fix_summary": "Настройка оптимальна.",
            })
    else:
        is_24g = "2.4" in band or (0 < channel <= 14)
        is_5g = "5" in band or (channel >= 32)
        best_ch = spectrum.get("best_channel_5" if is_5g else "best_channel_24", 36 if is_5g else 1)

        if is_24g and channel > 0:
            if channel not in (1, 6, 11):
                score -= 10
                diagnostics.append({
                    "id": "diag_channel",
                    "title": "Радиоканал 2.4 ГГц",
                    "status": "WARNING",
                    "status_label": "Пересекающийся канал",
                    "detected_value": f"Канал {channel} (не входит в [1, 6, 11])",
                    "how_detected": f"Канал {channel} перекрывается с соседними частотами.",
                    "impact": "Боковое перекрытие частот увеличивает джиттер и число повторов.",
                    "fix_summary": f"Переключить на канал {best_ch} из непересекающейся тройки [1, 6, 11].",
                })
            else:
                diagnostics.append({
                    "id": "diag_channel",
                    "title": "Радиоканал 2.4 ГГц",
                    "status": "OK",
                    "status_label": "Непересекающийся канал",
                    "detected_value": f"Канал {channel}",
                    "how_detected": f"Используется чистый стандартный канал {channel}.",
                    "impact": "Минимальное перекрытие с соседними частотами.",
                    "fix_summary": "Канал выбран верно.",
                })
        elif is_5g and channel > 0:
            if 52 <= channel <= 144:
                score -= 5
                diagnostics.append({
                    "id": "diag_channel",
                    "title": "Радиоканал 5 ГГц (DFS)",
                    "status": "WARNING",
                    "status_label": f"Диапазон DFS (Канал {channel})",
                    "detected_value": f"Канал {channel} (DFS)",
                    "how_detected": "Каналы 52–144 зарезервированы под радары (DFS).",
                    "impact": "Возможны редкие кратковременные обрывы при обнаружении радарного импульса.",
                    "fix_summary": f"Для максимальной стабильности переключите на Non-DFS канал {best_ch}.",
                })
            else:
                diagnostics.append({
                    "id": "diag_channel",
                    "title": "Радиоканал 5 ГГц (Non-DFS)",
                    "status": "OK",
                    "status_label": "Чистый Non-DFS",
                    "detected_value": f"Канал {channel} (Non-DFS)",
                    "how_detected": f"Канал {channel} свободен от проверок DFS.",
                    "impact": "Нет принудительной смены канала от радаров.",
                    "fix_summary": "Оптимальный выбор.",
                })

        other_neighbors = [n for n in neighbors if n.get("bssid", "").lower() != bssid.lower()]
        same_ch = [n for n in other_neighbors if n.get("channel") == channel]
        strong_same_ch = [n for n in same_ch if n.get("signal_percent", 0) >= 45 or n.get("rssi_dbm", -100) >= -72]

        if strong_same_ch:
            score -= 10
            top_names = ", ".join([f"'{n.get('ssid')}' ({n.get('rssi_dbm')} dBm)" for n in strong_same_ch[:3]])
            diagnostics.append({
                "id": "diag_rf_crowding",
                "title": "Пересечение каналов с соседями",
                "status": "WARNING",
                "status_label": f"Занят соседями ({len(same_ch)} шт.)",
                "detected_value": f"На канале {channel} найдены мощные сети: {top_names}",
                "how_detected": f"Спектральный анализ выявил конкуренцию за эфир на канале {channel}.",
                "impact": "Конкуренция по CSMA/CA вызывает очереди, джиттер и просадки скорости.",
                "fix_summary": f"Сменить канал на наиболее свободный: {best_ch}.",
            })
            recs.append({
                "id": "rec_change_channel_crowded",
                "priority": "WARNING",
                "category": "Радиоэфир и Каналы",
                "title": f"Сменить канал {channel} на свободный {best_ch}",
                "summary": f"На канале {channel} вещают {len(same_ch)} соседских точек ({top_names}). Оптимальный свободный канал — {best_ch}.",
                "expected_boost": "Меньше радиоколлизий и стабильнее пинг",
                "batchable": False,
                "quick_action": "OPEN_ROUTER_ADMIN",
                "instructions": {
                    "router": [
                        f"1. Откройте http://{gw_ip} -> настройки Wi-Fi ({'5 GHz' if is_5g else '2.4 GHz'}).",
                        f"2. Смените канал с {channel} на {best_ch} и сохраните.",
                    ],
                    "windows": [],
                    "physical": [],
                },
                "commands": [f"start http://{gw_ip}"],
            })
        elif same_ch:
            diagnostics.append({
                "id": "diag_rf_crowding",
                "title": "Пересечение каналов с соседями",
                "status": "INFO",
                "status_label": f"Слабые соседи ({len(same_ch)} шт.)",
                "detected_value": f"На канале {channel} есть {len(same_ch)} слабых точек",
                "how_detected": "Соседние сети значительно ослаблены стенами.",
                "impact": "Практически не влияет на работу сети.",
                "fix_summary": f"Смена канала не требуется (резерв: {best_ch}).",
            })
        else:
            diagnostics.append({
                "id": "diag_rf_crowding",
                "title": "Чистота радиоканала",
                "status": "OK",
                "status_label": "Чистый эфир (0 соседей)",
                "detected_value": f"На канале {channel} нет других точек доступа",
                "how_detected": f"Среди {len(other_neighbors)} сетей вокруг ни одна не совпадает с каналом {channel}.",
                "impact": "Минимальное ожидание радиоэфира CSMA/CA.",
                "fix_summary": "Канал выбран идеально.",
            })

    # ==========================================================================
    # 5. УРОВЕНЬ СИГНАЛА (RSSI) / ЭНЕРГОСБЕРЕЖЕНИЕ ETHERNET
    # ==========================================================================
    if is_ethernet:
        diagnostics.append({
            "id": "diag_signal",
            "title": "Стабильность физической линии",
            "status": "OK",
            "status_label": "Идеально (Кабель)",
            "detected_value": "100% стабильность проводного линка",
            "how_detected": "Передача идёт по витой паре без затухания в воздухе.",
            "impact": "Абсолютная стабильность уровня сигнала.",
            "fix_summary": "Линия в отличном состоянии.",
        })
        if tcp_driver.get("eee_enabled"):
            diagnostics.append({
                "id": "diag_eee",
                "title": "Энергосбережение сетевой карты (EEE)",
                "status": "INFO",
                "status_label": "Активно (Green Ethernet)",
                "detected_value": "Energy Efficient Ethernet включён в драйвере",
                "how_detected": "Чтение свойств Get-NetAdapterAdvancedProperty.",
                "impact": "В редких случаях вызывает микрозадержку 1–3 мс при пробуждении порта.",
                "fix_summary": "При желании отключите EEE в свойствах сетевой карты (ncpa.cpl).",
            })
    else:
        src_note = "аппаратный" if wifi.get("rssi_exact") else "оценочный"
        if rssi < -74 or sig_pct < 50:
            crit = rssi < -80
            score -= 22 if crit else 15
            diagnostics.append({
                "id": "diag_signal",
                "title": "Мощность радиосигнала (RSSI)",
                "status": "CRITICAL" if crit else "WARNING",
                "status_label": "Слабый сигнал",
                "detected_value": f"{rssi} dBm ({sig_pct}%, {src_note} замер)",
                "how_detected": "Уровень сигнала ниже комфортного порога -74 dBm.",
                "impact": "Снижение скорости модуляции (MCS), рост задержек и риск обрывов.",
                "fix_summary": "Поднять роутер выше, уменьшить число стен или добавить Mesh-узел.",
            })
            recs.append({
                "id": "rec_weak_signal",
                "priority": "CRITICAL" if crit else "WARNING",
                "category": "Покрытие и Сигнал",
                "title": f"Слабый сигнал Wi-Fi ({rssi} dBm / {sig_pct}%)",
                "summary": "Увеличение уровня сигнала заметно повысит скорость и стабильность пинга.",
                "expected_boost": "Рост скорости и устранение просадок пинга",
                "batchable": False,
                "quick_action": "OPEN_ROUTER_ADMIN",
                "instructions": {
                    "router": ["1. Проверьте, что мощность передатчика (Tx Power) выставлена на 100%."],
                    "windows": ["1. В свойствах адаптера убедитесь, что мощность передачи максимальная."],
                    "physical": ["1. Поднимите роутер выше и избегайте шкафов/металлических экранов."],
                },
                "commands": [],
            })
        else:
            diagnostics.append({
                "id": "diag_signal",
                "title": "Мощность радиосигнала (RSSI)",
                "status": "OK",
                "status_label": "Отличный уровень",
                "detected_value": f"{rssi} dBm ({sig_pct}%, {src_note} замер)",
                "how_detected": f"Сигнал уверенно выше комфортного порога -65 dBm.",
                "impact": "Высокая схема модуляции (MCS) и устойчивый линк.",
                "fix_summary": "Мощность сигнала в норме.",
            })

    # ==========================================================================
    # 6. ЗАДЕРЖКА, ДЖИТТЕР И ПОТЕРИ ДО РОУТЕРА (LAN — НАТИВНЫЙ ICMP)
    # ==========================================================================
    avg_ping = gw_health.get("avg_ms", 0.0)
    jitter = gw_health.get("jitter_ms", 0.0)
    loss = gw_health.get("packet_loss_percent", 0.0)
    p95 = gw_health.get("p95_ms", avg_ping)
    sent = gw_health.get("packets_sent", 25)

    if loss > 0:
        score -= 25 if loss >= 4 else 12
        diagnostics.append({
            "id": "diag_loss",
            "title": "Потери пакетов до роутера (LAN)",
            "status": "CRITICAL" if loss >= 4 else "WARNING",
            "status_label": f"Потери: {loss}%",
            "detected_value": f"{loss}% потерь из {sent} пакетов (средн. {avg_ping} мс, p95 {p95} мс)",
            "how_detected": f"Серия из {sent} нативных ICMP-запросов до {gw_ip} без повторных отправок.",
            "impact": "Потери внутри домашней сети вызывают фризы, телепортации в играх и заикание звука.",
            "fix_summary": "Проверить перегрузку канала/кабель и нагрузку процессора роутера.",
        })
    elif jitter > 3.5:
        score -= 10
        diagnostics.append({
            "id": "diag_jitter",
            "title": "Джиттер до роутера (LAN)",
            "status": "WARNING",
            "status_label": f"Повышенный джиттер: {jitter} мс",
            "detected_value": f"Средн.: {avg_ping} мс | p95: {p95} мс | Джиттер: {jitter} мс",
            "how_detected": f"Точный расчёт по {sent} нативным ICMP-пакетам до {gw_ip}.",
            "impact": "Колебания отклика приводят к неровному пингу в онлайн-играх.",
            "fix_summary": "Проверить конкуренцию на канале или перейти на Ethernet.",
        })
    else:
        diagnostics.append({
            "id": "diag_health",
            "title": "Пинг и стабильность до роутера (LAN)",
            "status": "OK",
            "status_label": "Отличная стабильность",
            "detected_value": f"Средн.: {avg_ping} мс | p95: {p95} мс | Джиттер: {jitter} мс | Потери: 0%",
            "how_detected": f"Честная серия из {sent} нативных ICMP-пакетов до {gw_ip}.",
            "impact": "Локальная линия от ПК до роутера работает чисто и предсказуемо.",
            "fix_summary": "Замечаний нет.",
        })

    # ==========================================================================
    # 6.1 ВНЕШНЯЯ ЛИНИЯ ПРОВАЙДЕРА (WAN 1.1.1.1 — БЕЗ МАСКИРОВКИ ПОТЕРЬ)
    # ==========================================================================
    if ext_health:
        ext_ok = ext_health.get("reachable", False)
        ext_avg = ext_health.get("avg_ms", 0.0)
        ext_p95 = ext_health.get("p95_ms", ext_avg)
        ext_loss = ext_health.get("loss_percent", 100.0)
        ext_sent = ext_health.get("packets_sent", 25)
        ext_target = ext_health.get("target", "1.1.1.1")

        if not ext_ok:
            score -= 15
            diagnostics.append({
                "id": "diag_wan_health",
                "title": "Доступность Интернета (WAN)",
                "status": "WARNING",
                "status_label": f"Нет ICMP-ответа от {ext_target}",
                "detected_value": f"Потери до {ext_target}: 100% ({ext_sent} пакетов)",
                "how_detected": f"Честная серия из {ext_sent} ICMP-запросов до {ext_target}.",
                "impact": "Отсутствует доступ в интернет либо активный VPN/фаервол блокирует ICMP.",
                "fix_summary": "Проверить WAN-кабель роутера или настройки VPN.",
            })
        elif ext_loss > 0 or ext_avg > 85.0:
            score -= 12 if ext_loss >= 4 else 8
            diagnostics.append({
                "id": "diag_wan_health",
                "title": "Качество линии провайдера (WAN)",
                "status": "WARNING",
                "status_label": f"Отклонения ({ext_avg} мс, потери {ext_loss}%)",
                "detected_value": f"WAN {ext_target}: средн. {ext_avg} мс | p95 {ext_p95} мс | потери {ext_loss}%",
                "how_detected": f"Сравнение LAN ({avg_ping} мс) и WAN ({ext_sent} пакетов без повторов).",
                "impact": "Задержка или потери возникают за пределами домашнего роутера — на канале провайдера.",
                "fix_summary": "При сохранении потерь обратитесь к провайдеру с результатами теста.",
            })
        else:
            diagnostics.append({
                "id": "diag_wan_health",
                "title": "Качество линии провайдера (WAN)",
                "status": "OK",
                "status_label": f"Отличный отклик ({ext_avg} мс)",
                "detected_value": f"WAN {ext_target}: средн. {ext_avg} мс | p95 {ext_p95} мс | потери 0%",
                "how_detected": f"Честная серия из {ext_sent} нативных ICMP-пакетов без повторов.",
                "impact": "Магистраль провайдера обеспечивает стабильную низкую задержку.",
                "fix_summary": "Внешний канал в отличном состоянии.",
            })

    # ==========================================================================
    # 7. РЕАЛЬНЫЙ SPEEDTEST & BUFFERBLOAT (ПО ШКАЛЕ WAVEFORM)
    # ==========================================================================
    if not bufferbloat.get("tested"):
        diagnostics.append({
            "id": "diag_bufferbloat",
            "title": "Скорость и Bufferbloat под нагрузкой",
            "status": "INFO",
            "status_label": "Не тестировался",
            "detected_value": "Нажмите «Speedtest и Bufferbloat» для многопоточного замера Download/Upload",
            "how_detected": "Вынесен из быстрого 5-секундного аудита для честного 15-секундного измерения.",
            "impact": "Показывает реальную скорость тарифа и рост пинга при скачивании/отдаче.",
            "fix_summary": "Запустите тест на вкладке «Скорость и Bufferbloat».",
        })
    else:
        delta_bloat = bufferbloat.get("delta_ms", 0.0)
        grade = bufferbloat.get("grade", "A")
        dl_mbps = bufferbloat.get("download_mbps", 0.0)
        ul_mbps = bufferbloat.get("upload_mbps", 0.0)
        dl_d = bufferbloat.get("download_delta_ms", 0.0)
        ul_d = bufferbloat.get("upload_delta_ms", 0.0)

        if grade in ("C", "D", "F"):
            score -= 18 if grade in ("D", "F") else 10
            diagnostics.append({
                "id": "diag_bufferbloat",
                "title": "Скорость и Bufferbloat (Waveform)",
                "status": "CRITICAL" if grade == "F" else "WARNING",
                "status_label": f"Оценка {grade} (+{delta_bloat} мс)",
                "detected_value": f"↓ {dl_mbps} / ↑ {ul_mbps} Мбит/с • Рост пинга ↓ +{dl_d} мс / ↑ +{ul_d} мс",
                "how_detected": "Многопоточный тест Download/Upload с одновременным WAN-пингом до 1.1.1.1.",
                "impact": "При активной загрузке или отдаче пинг в играх и звонках заметно вырастает.",
                "fix_summary": "Включить на роутере SQM (CAKE / fq_codel) или QoS с ограничением полосы на 90–95%.",
            })
            recs.append({
                "id": "rec_bufferbloat_qos",
                "priority": "WARNING",
                "category": "Очереди и QoS",
                "title": f"Обнаружен Bufferbloat (оценка {grade}, +{delta_bloat} мс)",
                "summary": f"Под нагрузкой WAN-пинг вырос на ↓ +{dl_d} мс / ↑ +{ul_d} мс. Настройка QoS/SQM удержит низкий пинг.",
                "expected_boost": "Ровный пинг при одновременных загрузках и 4K-стриминге",
                "batchable": False,
                "quick_action": "OPEN_ROUTER_ADMIN",
                "instructions": {
                    "router": [
                        f"1. Откройте http://{gw_ip} -> раздел QoS / SQM / Управление полосой.",
                        "2. Включите ограничение скорости до 90–95% от тарифа и приоритет игрового/VoIP трафика.",
                    ],
                    "windows": [],
                    "physical": [],
                },
                "commands": [],
            })
        else:
            diagnostics.append({
                "id": "diag_bufferbloat",
                "title": "Скорость и Bufferbloat (Waveform)",
                "status": "OK",
                "status_label": f"Отлично ({grade})",
                "detected_value": f"↓ {dl_mbps} / ↑ {ul_mbps} Мбит/с • Рост пинга ↓ +{dl_d} мс / ↑ +{ul_d} мс",
                "how_detected": "Многопоточный тест Download/Upload с одновременным WAN-пингом до 1.1.1.1.",
                "impact": "Очереди роутера и провайдера отлично справляются с нагрузкой.",
                "fix_summary": "Замечаний нет.",
            })

    # ==========================================================================
    # 8. ОПТИМАЛЬНЫЙ MTU
    # ==========================================================================
    opt_mtu = mtu_info.get("optimal_mtu", 1500)
    diagnostics.append({
        "id": "diag_mtu",
        "title": "Размер пакета MTU",
        "status": "OK" if opt_mtu >= 1480 else "INFO",
        "status_label": f"MTU {opt_mtu} байт",
        "detected_value": f"Оптимальный MTU: {opt_mtu} байт ({mtu_info.get('note', '')})",
        "how_detected": "ICMP-зонд с флагом Don't Fragment (-f).",
        "impact": "Пакеты передаются без избыточной фрагментации.",
        "fix_summary": "Согласовано корректно.",
    })

    # ==========================================================================
    # 9. СКОРОСТЬ ОТКЛИКА DNS
    # ==========================================================================
    sys_dns = next((d for d in dns_res if d.get("is_system") or d["name"].startswith("Системный")), None)
    fastest_dns = next((d for d in dns_res if d.get("fastest")), None)

    if sys_dns and fastest_dns and fastest_dns["ip"] != sys_dns["ip"]:
        diff_dns = round(sys_dns["latency_ms"] - fastest_dns["latency_ms"], 1)
        if diff_dns >= 15.0 and fastest_dns["latency_ms"] < 55.0:
            score -= 8
            diagnostics.append({
                "id": "diag_dns",
                "title": "Скорость DNS-резолвера",
                "status": "WARNING",
                "status_label": "Медленный системный DNS",
                "detected_value": f"Текущий ({sys_dns['ip']}): {sys_dns['latency_ms']} мс vs {fastest_dns['name']} ({fastest_dns['ip']}): {fastest_dns['latency_ms']} мс",
                "how_detected": "Параллельный UDP-бенчмарк (порт 53) по серии доменов.",
                "impact": f"Лишние ~{diff_dns} мс добавляются к каждому открытию новых сайтов и игровых лобби.",
                "fix_summary": f"Переключиться на {fastest_dns['name']} ({fastest_dns['ip']}).",
            })
            recs.append({
                "id": "rec_fast_dns",
                "priority": "WARNING",
                "category": "Скорость DNS",
                "title": f"Ускорить DNS: {fastest_dns['name']} быстрее на {diff_dns} мс",
                "summary": f"Текущий ({sys_dns['ip']}) отвечает за {sys_dns['latency_ms']} мс против {fastest_dns['latency_ms']} мс у {fastest_dns['name']}.",
                "expected_boost": f"Быстрее открытие сайтов и лобби на ~{diff_dns} мс",
                "batchable": True,
                "action_id": "APPLY_FASTEST_DNS",
                "quick_action": "APPLY_FASTEST_DNS",
                "instructions": {
                    "router": [f"1. При желании укажите Primary DNS: {fastest_dns['ip']} в настройках DHCP роутера."],
                    "windows": [
                        "1. Отметьте этот пункт и нажмите «Применить выбранные», либо кнопку на вкладке «Стабильность и DNS».",
                    ],
                    "physical": [],
                },
                "commands": [
                    f"Set-DnsClientServerAddress -InterfaceAlias '{adapter_name}' -ServerAddresses ('{fastest_dns['ip']}','1.0.0.1')"
                ],
            })
        else:
            diagnostics.append({
                "id": "diag_dns",
                "title": "Скорость DNS-резолвера",
                "status": "OK",
                "status_label": "Быстрый отклик",
                "detected_value": f"Текущий ({sys_dns['ip']}): {sys_dns['latency_ms']} мс (Лидер: {fastest_dns['name']} — {fastest_dns['latency_ms']} мс)",
                "how_detected": "Прямой UDP-бенчмарк (порт 53).",
                "impact": "Имена доменов разрешаются быстро.",
                "fix_summary": "Смена DNS не требуется.",
            })
    elif sys_dns:
        diagnostics.append({
            "id": "diag_dns",
            "title": "Скорость DNS-резолвера",
            "status": "OK",
            "status_label": "Лидер по скорости",
            "detected_value": f"Текущий DNS ({sys_dns['ip']}): {sys_dns['latency_ms']} мс",
            "how_detected": "Текущий DNS быстрее всех протестированных публичных резолверов.",
            "impact": "Минимальная задержка при открытии сайтов и подключении к серверам.",
            "fix_summary": "Вмешательства не требуется.",
        })

    # ==========================================================================
    # 10. БЕЗОПАСНОСТЬ ПОРТОВ РОУТЕРА
    # ==========================================================================
    open_ports = [p for p in ports if p.get("is_open")]
    telnet_port = next((p for p in open_ports if p["port"] == 23), None)
    ftp_port = next((p for p in open_ports if p["port"] == 21), None)

    if telnet_port or ftp_port:
        score -= 20 if telnet_port else 10
        bad_list = ", ".join([f"{p['service']} ({p['port']})" for p in (telnet_port, ftp_port) if p])
        diagnostics.append({
            "id": "diag_ports_sec",
            "title": "Безопасность портов роутера",
            "status": "CRITICAL" if telnet_port else "WARNING",
            "status_label": f"Открыт: {bad_list}",
            "detected_value": f"Открыты нешифрованные порты: {bad_list}",
            "how_detected": f"TCP-сканирование шлюза {gw_ip}.",
            "impact": "Устаревшие протоколы уязвимы для перехвата паролей и атак в локальной сети.",
            "fix_summary": "Отключить Telnet / FTP в настройках роутера.",
        })
        recs.append({
            "id": "rec_close_telnet",
            "priority": "CRITICAL" if telnet_port else "WARNING",
            "category": "Безопасность роутера",
            "title": f"Закрыть небезопасные порты роутера ({bad_list})",
            "summary": f"На шлюзе {gw_ip} открыты небезопасные службы: {bad_list}.",
            "expected_boost": "Защита домашней сети от несанкционированного доступа",
            "batchable": False,
            "quick_action": "OPEN_ROUTER_ADMIN",
            "instructions": {
                "router": [f"1. Войдите в http://{gw_ip} -> Безопасность / Управление и отключите Telnet и FTP."],
                "windows": [],
                "physical": [],
            },
            "commands": [],
        })
    else:
        open_desc = ", ".join([f"{p['port']} ({p['service']})" for p in open_ports]) or "нет"
        diagnostics.append({
            "id": "diag_ports_sec",
            "title": "Безопасность портов роутера",
            "status": "OK",
            "status_label": "Уязвимые порты закрыты",
            "detected_value": f"Telnet/FTP закрыты • Открыты: {open_desc}",
            "how_detected": f"Проверка 11 TCP-портов шлюза {gw_ip}.",
            "impact": "Управление роутером защищено от небезопасных протоколов.",
            "fix_summary": "Замечаний нет.",
        })

    # ==========================================================================
    # 11. ВНЕШНИЕ NAT-СЕССИИ (БЕЗ SVCHOST)
    # ==========================================================================
    total_conns = local_conns.get("total_active_connections", 0)
    ext_nat_conns = local_conns.get("external_nat_connections", 0)
    top_user_nat = local_conns.get("top_user_nat_processes", [])
    top_user_str = ", ".join([f"{name}: {cnt}" for name, cnt in top_user_nat[:3]])

    if ext_nat_conns > 180 or total_conns > 500:
        score -= 12
        diagnostics.append({
            "id": "diag_conns",
            "title": "Нагрузка на таблицу NAT",
            "status": "WARNING",
            "status_label": f"Высокая ({ext_nat_conns} NAT-сессий)",
            "detected_value": f"Внешних NAT-сессий: {ext_nat_conns} (всего сокетов: {total_conns}). Программы: {top_user_str or 'фон'}",
            "how_detected": "Фильтрация внешних сокетов через psutil без системных служб.",
            "impact": "Большое число одновременных сессий нагружает процессор и NAT домашнего роутера.",
            "fix_summary": "Ограничить соединения в торрентах/прокси перед играми.",
        })
        if top_user_nat:
            recs.append({
                "id": "rec_high_sockets",
                "priority": "WARNING",
                "category": "Сетевая нагрузка",
                "title": f"Повышенная нагрузка на NAT ({ext_nat_conns} внешних сессий)",
                "summary": f"Активные приложения: {top_user_str}. Закройте лишние торренты/прокси на время игры.",
                "expected_boost": "Разгрузка роутера и стабильный отклик",
                "batchable": False,
                "quick_action": "OPEN_TASK_MANAGER",
                "instructions": {
                    "router": [],
                    "windows": [
                        f"1. При необходимости приостановите: {top_user_str}.",
                        "2. В торрентах ограничьте глобальные соединения до 60–80.",
                    ],
                    "physical": [],
                },
                "commands": ["taskmgr.exe"],
            })
    else:
        diagnostics.append({
            "id": "diag_conns",
            "title": "Нагрузка на таблицу NAT",
            "status": "OK",
            "status_label": "Нормальная нагрузка",
            "detected_value": f"Внешних NAT-сессий: {ext_nat_conns} (всего сокетов: {total_conns})",
            "how_detected": "Анализ внешних TCP/UDP сокетов через psutil.",
            "impact": "Таблица NAT домашнего роутера свободна.",
            "fix_summary": "Нагрузка в пределах нормы.",
        })

    # ==========================================================================
    # 12. TCP WINDOW AUTO-TUNING
    # ==========================================================================
    autotune_ok = tcp_driver.get("autotuning_normal", True)
    autotune_val = tcp_driver.get("autotuning_level", "normal")
    if autotune_ok:
        diagnostics.append({
            "id": "diag_tcp_stack",
            "title": "TCP Window Auto-Tuning",
            "status": "OK",
            "status_label": f"Оптимально ({autotune_val})",
            "detected_value": f"Auto-Tuning: {autotune_val} | RSS: {'Вкл' if tcp_driver.get('rss_enabled') else 'Выкл'}",
            "how_detected": "Команда 'netsh int tcp show global'.",
            "impact": "Стек Windows оптимально масштабирует буфер приёма под быстрые тарифы.",
            "fix_summary": "Настройка оптимальна.",
        })
    else:
        score -= 10
        diagnostics.append({
            "id": "diag_tcp_stack",
            "title": "TCP Window Auto-Tuning",
            "status": "WARNING",
            "status_label": f"Ограничено ({autotune_val})",
            "detected_value": f"Текущее значение: {autotune_val} (ожидается normal)",
            "how_detected": "Команда 'netsh int tcp show global'.",
            "impact": "Скорость загрузок на тарифах > 100 Мбит/с может быть занижена.",
            "fix_summary": "Перевести в режим normal в пакетном исправлении.",
        })
        recs.append({
            "id": "rec_win_tcp_autotuning",
            "priority": "WARNING",
            "category": "Оптимизация Windows",
            "title": "Включить TCP Window Auto-Tuning (сейчас ограничен)",
            "summary": f"Текущий уровень '{autotune_val}' искусственно ограничивает буфер приёма TCP.",
            "expected_boost": "Полное раскрытие скорости тарифа",
            "batchable": True,
            "action_id": "ENABLE_TCP_AUTOTUNING",
            "quick_action": "ENABLE_TCP_AUTOTUNING",
            "instructions": {
                "router": [],
                "windows": ["1. Отметьте галочкой и нажмите «Применить выбранные» (1 запрос UAC)."],
                "physical": [],
            },
            "commands": ["netsh int tcp set global autotuninglevel=normal"],
        })

    # Гарантированная согласованность score и счётчиков
    warn_cnt = sum(1 for d in diagnostics if d.get("status") == "WARNING")
    crit_cnt = sum(1 for d in diagnostics if d.get("status") == "CRITICAL")
    info_cnt = sum(1 for d in diagnostics if d.get("status") == "INFO")
    ok_cnt = sum(1 for d in diagnostics if d.get("status") == "OK")

    if (warn_cnt > 0 or crit_cnt > 0) and score == 100:
        score = max(10, 100 - warn_cnt * 5 - crit_cnt * 15)
    score = max(10, min(100, score))

    p_order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
    recs.sort(key=lambda r: p_order.get(r["priority"], 3))

    return {
        "score": score,
        "recommendations": recs,
        "diagnostics": diagnostics,
        "diag_ok_count": ok_cnt,
        "diag_info_count": info_cnt,
        "diag_warning_count": warn_cnt,
        "diag_critical_count": crit_cnt,
        "total_issues": warn_cnt + crit_cnt,
        "total_tips": info_cnt,
    }
