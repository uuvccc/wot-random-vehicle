#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
install_gui.py —— 图形界面一键安装 MOD
==========================================
tkinter GUI: 选择游戏目录 -> 自动探测版本 -> 安装 wotmod + 配置。
附带 MOD 配置编辑(按键/筛选), 保存后运行中的游戏约 1 秒内自动生效。
复用 install_wotmod.py / build_wotmod.py 的逻辑。

用法:
  python install_gui.py        # 或双击 install_gui.bat
"""

import json
import os
import queue
import shutil
import threading
import tkinter as tk
import xml.etree.ElementTree as ET
from tkinter import filedialog, messagebox, ttk

from build_wotmod import (CONFIG, SETTINGS_FILE, WOTMOD, deploy,
                          detect_version)
from install_wotmod import (DEFAULT_GAME_ROOT, autostart_enabled,
                            disable_autostart, enable_autostart,
                            find_game_root)

# MOD 运行时导出的车库清单文件名(位于游戏根目录)
VEHICLES_FILE = 'mod_random_vehicle.vehicles.json'
VEHICLES_POLL_MS = 2000  # 车库清单热加载轮询间隔(毫秒)

ICON_TEXT = 'WOT Random Vehicle MOD 安装器'


class MultiSelectCombo(ttk.Frame):
    """多选下拉: 按钮显示已选项, 点击展开带复选框的列表, 点空处收起。"""

    _STYLE = 'MultiSelect.TButton'

    def __init__(self, master, options, width=26, command=None, **kw):
        ttk.Frame.__init__(self, master, **kw)
        self._items = list(options)          # [(value, label)]
        self._vars = {}
        self._popup = None
        self._bind_id = None
        self._command = command              # 勾选变化回调(可选)
        ttk.Style().configure(self._STYLE, anchor='w')
        self._btn = ttk.Button(self, command=self._toggle, width=width,
                               style=self._STYLE)
        self._btn.pack(fill='x')
        for value, _label in self._items:
            self._vars[value] = tk.IntVar(value=0)
        self._update_text()

    def get(self):
        """返回逗号分隔的已选值; 空串表示"全部"。"""
        return ','.join(value for value, _ in self._items
                        if self._vars[value].get())

    def set(self, csv):
        selected = set(x.strip() for x in (csv or '').split(',') if x.strip())
        for value, _ in self._items:
            self._vars[value].set(1 if value in selected else 0)
        self._update_text()

    def _update_text(self):
        labels = [label for value, label in self._items
                  if self._vars[value].get()]
        self._btn.configure(
            text=(u'、'.join(labels) if labels else u'全部') + u'  ▼')
        if self._command is not None:
            self._command()

    def _toggle(self):
        self._close() if self._popup is not None else self._open()

    def _open(self):
        top = tk.Toplevel(self)
        top.wm_overrideredirect(True)
        try:
            top.wm_attributes('-topmost', True)
        except tk.TclError:
            pass
        frame = ttk.Frame(top, relief='solid', borderwidth=1)
        frame.pack(fill='both', expand=True)
        for value, label in self._items:
            ttk.Checkbutton(frame, text=label, variable=self._vars[value],
                            command=self._update_text).pack(
                                anchor='w', padx=8, pady=1)
        top.update_idletasks()
        top.geometry('+%d+%d' % (
            self._btn.winfo_rootx(),
            self._btn.winfo_rooty() + self._btn.winfo_height()))
        top.bind('<Escape>', lambda e: self._close())
        self._popup = top
        self._bind_id = self.winfo_toplevel().bind(
            '<Button-1>', self._on_root_click, add='+')

    def _on_root_click(self, event):
        # 点按钮本身交给 Button 的 command 处理, 其余位置收起
        if self._popup is not None and event.widget is not self._btn:
            self._close()

    def _close(self):
        if self._popup is not None:
            self._popup.destroy()
            self._popup = None
        if self._bind_id is not None:
            self._bind_id, bid = None, self._bind_id
            self.winfo_toplevel().unbind('<Button-1>', bid)


# ---------------- MOD 配置选项 ----------------
KEY_CHOICES = ['KEY_F%d' % i for i in range(1, 13)] + [
    'KEY_G', 'KEY_H', 'KEY_J', 'KEY_K', 'KEY_L']
PREMIUM_MODES = ['不限', '只要金币车', '只要银币车']
CLASSES = [('lightTank', '轻坦'), ('mediumTank', '中坦'), ('heavyTank', '重坦'),
           ('AT-SPG', '坦克歼击车'), ('SPG', '自行火炮')]
NATIONS = [(0, '苏联'), (1, '德国'), (2, '美国'), (3, '法国'), (4, '英国'),
           (5, '中国'), (6, '日本'), (7, '捷克'), (8, '瑞典'), (9, '波兰'),
           (10, '意大利')]

CONFIG_TEMPLATE = u'''<?xml version="1.0" encoding="UTF-8"?>
<root>
    <!-- 触发键: Keys 模块中的常量名, 例如 KEY_F10 / KEY_F11 / KEY_F12 -->
    <key>{key}</key>
    <!-- 按键轮询间隔(秒), 越小越灵敏, 0.10~0.20 为宜 -->
    <interval>{interval}</interval>

    <!-- ================= 筛选配置 ================= -->
    <!-- F11 随机选车时, 只从符合以下条件的车中随机。
         保存后运行中的游戏约 1 秒内自动生效, 无需重启。 -->
    <filters>
        <!-- 金币车: 0=不限  1=只要金币车  2=只要银币车 -->
        <premiumMode>{premium}</premiumMode>

        <!-- 坦克类型: lightTank 轻坦 / mediumTank 中坦 / heavyTank 重坦 /
             AT-SPG 坦克歼击车 / SPG 自行火炮
             多选用逗号分隔, 留空=全部
             例: <classes>heavyTank,mediumTank</classes> -->
        <classes>{classes}</classes>

        <!-- 国家(数字ID): 0=苏联 1=德国 2=美国 3=法国 4=英国 5=中国 6=日本
             7=捷克斯洛伐克 8=瑞典 9=波兰 10=意大利
             多选用逗号分隔, 留空=全部
             例: <nations>5,0</nations> -->
        <nations>{nations}</nations>

        <!-- 等级: 1 ~ 10, 多选用逗号分隔, 留空=全部
             例: <tiers>8,9,10</tiers> -->
        <tiers>{tiers}</tiers>

        <!-- 黑名单: 不参与随机的车辆 intCD, 逗号分隔, 留空=不排除任何车
             一般由安装器界面勾选维护 -->
        <blacklist>{blacklist}</blacklist>
    </filters>
</root>
'''


def load_settings():
    try:
        with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def save_settings(data):
    try:
        with open(SETTINGS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


class InstallerGUI(object):

    def __init__(self):
        self.root = tk.Tk()
        self.root.title(ICON_TEXT)
        self.root.minsize(680, 560)
        self.log_queue = queue.Queue()
        self.worker = None
        self._veh_mtime = None   # 已加载清单的 mtime, 用于热加载判定
        self._veh_size = None    # 已加载清单的字节数
        self._veh_path = None    # 已加载清单的路径(MOD 可能写到多个位置)
        self._veh_missing = False
        self._veh_rows = []      # 最近一次读取的车库车辆数据
        self._blacklist = set()  # 不参与随机的车辆 intCD 集合
        self._veh_updated = None

        settings = load_settings()
        saved_root = settings.get('game_root')
        initial = find_game_root(saved_root) or saved_root or DEFAULT_GAME_ROOT

        self._build_widgets(initial)
        self.root.after(100, self._pump_log)
        self.root.after(200, self._validate_game_root)
        # 定时热加载车库清单: 游戏运行中文件更新后列表自动刷新
        self.root.after(VEHICLES_POLL_MS, self._poll_vehicles)
        # 手动输入目录后, 回车或失焦时重新校验
        self.game_root_var.trace_add('write', self._on_game_root_changed)

    # ---------- UI ----------

    def _build_widgets(self, initial_root):
        pad = {'padx': 6, 'pady': 2}

        main = ttk.Frame(self.root, padding=6)
        main.pack(fill='both', expand=True)

        # 游戏目录
        row1 = ttk.Frame(main)
        row1.pack(fill='x', **pad)
        ttk.Label(row1, text='游戏目录:').pack(side='left')
        self.game_root_var = tk.StringVar(value=initial_root)
        ttk.Entry(row1, textvariable=self.game_root_var).pack(
            side='left', fill='x', expand=True, padx=6)
        ttk.Button(row1, text='浏览...', command=self._browse_game_root).pack(
            side='left', padx=(0, 6))
        ttk.Button(row1, text='自动探测', command=self._auto_detect).pack(
            side='left')

        # 版本号(自动探测填充, 可手动修改覆盖)
        row2 = ttk.Frame(main)
        row2.pack(fill='x', **pad)
        ttk.Label(row2, text='客户端版本:').pack(side='left')
        self.version_var = tk.StringVar(value='')
        self.version_entry = ttk.Entry(row2, textvariable=self.version_var,
                                       width=16)
        self.version_entry.pack(side='left', padx=6)
        ttk.Label(row2, text='(自动从 paths.xml 探测, 可手动修改)',
                  foreground='#666').pack(side='left')

        # MOD 配置区
        self._build_config_widgets(main, pad)

        # 状态行
        self.status_var = tk.StringVar(value='')
        ttk.Label(main, textvariable=self.status_var,
                  foreground='#0a7').pack(fill='x', **pad)

        # 车库车辆列表
        self._build_vehicle_widgets(main, pad)

        # 日志区
        self.log_text = tk.Text(main, height=5, state='disabled',
                                font=('Consolas', 9), wrap='word')
        self.log_text.pack(fill='both', expand=True, **pad)

        # 按钮区
        row3 = ttk.Frame(main)
        row3.pack(fill='x', **pad)
        ttk.Button(row3, text='保存配置', command=self._on_save_config).pack(
            side='left')
        self.autosync_var = tk.BooleanVar(value=autostart_enabled())
        ttk.Checkbutton(row3, text='客户端更新后自动重装(开机常驻)',
                        variable=self.autosync_var,
                        command=self._on_toggle_autosync).pack(
                            side='left', padx=(12, 0))
        self.install_btn = ttk.Button(row3, text='安装',
                                      command=self._start_install)
        self.install_btn.pack(side='right')
        ttk.Button(row3, text='退出', command=self.root.destroy).pack(
            side='right', padx=(0, 10))

        self._load_config_into_ui()

    def _build_config_widgets(self, main, pad):
        cfg = ttk.LabelFrame(
            main, padding=4,
            text='MOD 配置 (保存后约 1 秒生效, 多选不勾=全部)')
        cfg.pack(fill='x', **pad)

        row1 = ttk.Frame(cfg)
        row1.pack(fill='x')
        ttk.Label(row1, text='触发键:').pack(side='left')
        self.key_var = tk.StringVar(value='KEY_F11')
        ttk.Combobox(row1, textvariable=self.key_var, values=KEY_CHOICES,
                     width=10).pack(side='left', padx=(2, 8))
        ttk.Label(row1, text='间隔:').pack(side='left')
        self.interval_var = tk.StringVar(value='0.15')
        ttk.Entry(row1, textvariable=self.interval_var,
                  width=5).pack(side='left', padx=2)
        ttk.Label(row1, text='秒(0.10~0.20)', foreground='#666').pack(
            side='left')

        row2 = ttk.Frame(cfg)
        row2.pack(fill='x')
        ttk.Label(row2, text='金币车:').pack(side='left')
        self.premium_var = tk.StringVar(value=PREMIUM_MODES[0])
        premium_box = ttk.Combobox(row2, textvariable=self.premium_var,
                                   values=PREMIUM_MODES, width=9,
                                   state='readonly')
        premium_box.pack(side='left', padx=(2, 8))
        premium_box.bind('<<ComboboxSelected>>',
                         lambda e: self._render_vehicle_rows())
        ttk.Label(row2, text='类型:').pack(side='left')
        self.classes_combo = MultiSelectCombo(
            row2, CLASSES, width=22, command=self._render_vehicle_rows)
        self.classes_combo.pack(side='left', padx=2)

        row3 = ttk.Frame(cfg)
        row3.pack(fill='x')
        ttk.Label(row3, text='国家:').pack(side='left')
        self.nations_combo = MultiSelectCombo(
            row3, [('%d' % n, '%d %s' % (n, s)) for n, s in NATIONS],
            width=32, command=self._render_vehicle_rows)
        self.nations_combo.pack(side='left', padx=2)

        row4 = ttk.Frame(cfg)
        row4.pack(fill='x')
        ttk.Label(row4, text='等级:').pack(side='left')
        self.tiers_combo = MultiSelectCombo(
            row4, [('%d' % t, '%d 级' % t) for t in range(1, 11)], width=32,
            command=self._render_vehicle_rows)
        self.tiers_combo.pack(side='left', padx=2)

    # ---------- 辅助 ----------

    def log(self, msg):
        self.log_queue.put(msg)

    def _append_log(self, msg):
        self.log_text.configure(state='normal')
        self.log_text.insert('end', msg + '\n')
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def _pump_log(self):
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        self.root.after(100, self._pump_log)

    def _on_game_root_changed(self, *_):
        # 输入每个字符都会触发, 用 300ms 防抖后再校验
        if getattr(self, '_validate_job', None):
            self.root.after_cancel(self._validate_job)
        self._validate_job = self.root.after(300, self._validate_game_root)

    def _validate_game_root(self):
        self._validate_job = None
        root = self.game_root_var.get().strip()
        if root and os.path.exists(os.path.join(root, 'paths.xml')):
            self.status_var.set('目录有效: 找到 paths.xml')
            ver = detect_version(root)
            if ver:
                self.version_var.set(ver)
            self._refresh_vehicles()
        else:
            self.status_var.set('未找到 paths.xml, 请确认目录是否为游戏根目录 '
                                '(或手动指定版本后继续)')

    def _browse_game_root(self):
        chosen = filedialog.askdirectory(
            initialdir=self.game_root_var.get() or '/',
            title='选择游戏根目录 (包含 paths.xml / WorldOfTanks.exe)')
        if chosen:
            self.game_root_var.set(os.path.normpath(chosen))

    def _auto_detect(self):
        found = find_game_root()
        if found:
            self.game_root_var.set(found)
            self.log('自动探测到游戏目录: %s' % found)
        else:
            messagebox.showwarning(
                '未找到游戏', '自动探测失败, 请点"浏览..."手动选择游戏目录。\n'
                '默认位置: %s' % DEFAULT_GAME_ROOT)

    def _build_vehicle_widgets(self, main, pad):
        box = ttk.LabelFrame(main, padding=4,
                             text='车库车辆 (勾选/取消黑名单, 双击行也可切换)')
        box.pack(fill='both', expand=True, **pad)

        bar = ttk.Frame(box)
        bar.pack(fill='x', pady=(0, 2))
        self.veh_count_var = tk.StringVar(value='尚未读取')
        ttk.Label(bar, textvariable=self.veh_count_var).pack(side='left')
        ttk.Button(bar, text='刷新列表',
                   command=self._refresh_vehicles).pack(side='right')
        self.only_pool_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text='只看参与随机的车',
                        variable=self.only_pool_var,
                        command=self._render_vehicle_rows).pack(side='right',
                                                                padx=(0, 8))

        actions = ttk.Frame(box)
        actions.pack(fill='x', pady=(0, 2))
        ttk.Button(actions, text='加入黑名单(不参与随机)',
                   command=lambda: self._change_blacklist(True)).pack(
                       side='left')
        ttk.Button(actions, text='移出黑名单',
                   command=lambda: self._change_blacklist(False)).pack(
                       side='left', padx=6)
        ttk.Button(actions, text='清空黑名单',
                   command=self._clear_blacklist).pack(side='left')
        ttk.Label(actions, text='黑名单中的车不参与 F11 随机',
                  foreground='#666').pack(side='right')

        wrap = ttk.Frame(box)
        wrap.pack(fill='both', expand=True)
        cols = ('name', 'status', 'class', 'pay', 'nation', 'tier')
        self.veh_tree = ttk.Treeview(wrap, columns=cols, show='headings',
                                     height=5, selectmode='extended')
        for col, title, width in (('name', '车辆', 220),
                                  ('status', '随机池', 90),
                                  ('class', '类型', 100),
                                  ('pay', '金币/银币', 80),
                                  ('nation', '国家', 70),
                                  ('tier', '等级', 50)):
            self.veh_tree.heading(col, text=title)
            self.veh_tree.column(col, width=width, anchor='w')
        self.veh_tree.tag_configure('blacklist', foreground='#b00020')
        self.veh_tree.tag_configure('filtered', foreground='#888')
        self.veh_tree.bind('<Double-1>', self._on_veh_double_click)
        scroll = ttk.Scrollbar(wrap, orient='vertical',
                               command=self.veh_tree.yview)
        self.veh_tree.configure(yscrollcommand=scroll.set)
        self.veh_tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')

    @staticmethod
    def _vehicles_candidates(game_root):
        """MOD 可能写入的清单路径: 游戏根 + 常见客户端子目录, 按 mtime 倒序。"""
        paths = [os.path.join(game_root, VEHICLES_FILE)]
        for sub in ('win64', 'win32', 'bin64', 'bin32'):
            paths.append(os.path.join(game_root, sub, VEHICLES_FILE))
        found = [p for p in paths if os.path.isfile(p)]
        try:
            found.sort(key=os.path.getmtime, reverse=True)
        except OSError:
            pass
        return found

    def _refresh_vehicles(self, force=True):
        """读取 MOD 导出的车库清单并显示。force=False 时仅在文件变化后重绘。"""
        game_root = self.game_root_var.get().strip()
        if not game_root or not os.path.isdir(game_root):
            self.veh_tree.delete(*self.veh_tree.get_children())
            self._veh_mtime = self._veh_size = self._veh_path = None
            self._veh_missing = True
            self._veh_rows = []
            self.veh_count_var.set('请先设置有效的游戏目录')
            return
        paths = self._vehicles_candidates(game_root)
        if not paths:
            if not self._veh_missing:
                self.veh_tree.delete(*self.veh_tree.get_children())
                self._veh_missing = True
            self._veh_mtime = self._veh_size = self._veh_path = None
            self._veh_rows = []
            self.veh_count_var.set(
                '未找到车辆数据: 启动游戏进入车库约 10 秒后自动生成')
            return
        self._veh_missing = False
        path = paths[0]
        try:
            mtime = os.path.getmtime(path)
            size = os.path.getsize(path)
        except OSError:
            return
        # 热加载: 路径/时间戳/大小都未变化则跳过
        if (not force and path == self._veh_path
                and mtime == self._veh_mtime and size == self._veh_size):
            return
        try:
            with open(path, 'r', encoding='utf-8') as fp:
                data = json.load(fp)
        except (OSError, ValueError) as exc:
            self.veh_count_var.set('读取失败: %r' % (exc,))
            return
        rows = data.get('vehicles') or []
        self._veh_rows = rows
        self._veh_mtime = mtime
        self._veh_size = size
        self._veh_path = path
        self._veh_updated = data.get('updated')
        self._render_vehicle_rows()

    @staticmethod
    def _csv_values(csv):
        return set(x.strip() for x in (csv or '').split(',') if x.strip())

    def _is_pool_vehicle(self, row):
        """按界面当前筛选条件 + 黑名单判断是否参与 F11 随机。"""
        cd = row.get('intCD')
        if cd in self._blacklist:
            return False
        try:
            premium = PREMIUM_MODES.index(self.premium_var.get())
        except ValueError:
            premium = 0
        if premium == 1 and not row.get('premium'):
            return False
        if premium == 2 and row.get('premium'):
            return False
        classes = self._csv_values(self.classes_combo.get())
        if classes and (row.get('class') or '?') not in classes:
            return False
        nations = self._csv_values(self.nations_combo.get())
        if nations and str(row.get('nationID')) not in nations:
            return False
        tiers = self._csv_values(self.tiers_combo.get())
        if tiers and str(row.get('level')) not in tiers:
            return False
        return True

    def _pool_count(self):
        return sum(1 for r in self._veh_rows if self._is_pool_vehicle(r))

    def _render_vehicle_rows(self):
        """按当前筛选/黑名单重绘车辆列表; 未加载数据时安全跳过。"""
        tree = getattr(self, 'veh_tree', None)
        if tree is None:
            return
        cls_map = dict(CLASSES)
        nat_map = dict(NATIONS)
        only_pool = bool(getattr(self, 'only_pool_var', None)
                         and self.only_pool_var.get())
        tree.delete(*tree.get_children())
        for r in self._veh_rows:
            cd = r.get('intCD')
            in_pool = self._is_pool_vehicle(r)
            if cd in self._blacklist:
                status, tag = '✗ 黑名单', 'blacklist'
            elif not in_pool:
                status, tag = '✗ 筛选排除', 'filtered'
            else:
                status, tag = '✓ 参与', ''
            if only_pool and not in_pool:
                continue
            level = r.get('level')
            tree.insert('', 'end', iid=str(cd), values=(
                r.get('name') or '?',
                status,
                cls_map.get(r.get('class'), r.get('class') or '?'),
                '金币' if r.get('premium') else '银币',
                nat_map.get(r.get('nationID'), r.get('nationID')),
                level if level is not None else '?',
            ), tags=(tag,) if tag else ())
        if getattr(self, 'veh_count_var', None) is not None and self._veh_rows:
            self.veh_count_var.set(
                '共 %d 辆, 参与随机 %d 辆 (数据时间: %s)' %
                (len(self._veh_rows), self._pool_count(),
                 getattr(self, '_veh_updated', None) or '未知'))

    def _selected_cds(self):
        cds = []
        for iid in self.veh_tree.selection():
            try:
                cds.append(int(iid))
            except (TypeError, ValueError):
                continue
        return cds

    def _on_veh_double_click(self, _event=None):
        cds = self._selected_cds()
        if not cds:
            return
        # 双击切换: 已在黑名单的移出, 否则加入
        self._change_blacklist(not all(cd in self._blacklist for cd in cds))

    def _change_blacklist(self, add):
        cds = self._selected_cds()
        if not cds:
            messagebox.showinfo('未选择车辆', '请先在列表中选择要操作的车辆。')
            return
        new = (self._blacklist | set(cds)) if add else \
            (self._blacklist - set(cds))
        if new == self._blacklist:
            return
        self._blacklist = new
        self._render_vehicle_rows()
        if self._save_config():
            self.log('黑名单已更新: %d 辆车不参与随机(游戏内约 1 秒生效)。'
                     % len(self._blacklist))
        else:
            self.log('[警告] 黑名单未能保存, 请检查上方配置项。')

    def _clear_blacklist(self):
        if not self._blacklist:
            return
        if not messagebox.askokcancel('清空黑名单',
                                      '确定清空黑名单? 所有车都会重新参与随机。'):
            return
        self._blacklist = set()
        self._render_vehicle_rows()
        if self._save_config():
            self.log('黑名单已清空, 所有筛选通过的车辆重新参与随机。')

    def _poll_vehicles(self):
        """定时热加载: MOD 在游戏内更新清单文件后, 列表自动刷新。"""
        try:
            self._refresh_vehicles(force=False)
            self.root.after(VEHICLES_POLL_MS, self._poll_vehicles)
        except tk.TclError:
            pass  # 窗口已关闭

    # ---------- MOD 配置 ----------

    @staticmethod
    def _norm_csv(text):
        return ','.join(x.strip() for x in (text or '').split(',') if x.strip())

    def _load_config_into_ui(self):
        """把仓库里的 randomVehicle.xml 当前值填入界面。"""
        try:
            root = ET.parse(CONFIG).getroot()
        except Exception as exc:  # noqa: BLE001
            self.log('读取配置失败(使用默认值): %r' % (exc,))
            return
        key = (root.findtext('key') or '').strip()
        if key:
            self.key_var.set(key)
        interval = (root.findtext('interval') or '').strip()
        if interval:
            self.interval_var.set(interval)
        f = root.find('filters')
        if f is None:
            return
        try:
            pm = int((f.findtext('premiumMode') or '0').strip())
        except ValueError:
            pm = 0
        self.premium_var.set(PREMIUM_MODES[pm] if 0 <= pm < len(PREMIUM_MODES)
                             else PREMIUM_MODES[0])
        self.classes_combo.set((f.findtext('classes') or '').strip())
        self.nations_combo.set((f.findtext('nations') or '').strip())
        self.tiers_combo.set((f.findtext('tiers') or '').strip())
        self._blacklist = set()
        for x in (f.findtext('blacklist') or '').split(','):
            x = x.strip()
            if x:
                try:
                    self._blacklist.add(int(x))
                except ValueError:
                    continue
        self._render_vehicle_rows()

    def _save_config(self):
        """把界面值写回 randomVehicle.xml; 返回是否成功。"""
        key = self.key_var.get().strip() or 'KEY_F11'
        if not key.startswith('KEY_'):
            messagebox.showerror('按键无效',
                                 '触发键必须是 Keys 模块常量名(以 KEY_ 开头)。')
            return False
        try:
            interval = float(self.interval_var.get().strip())
            if interval <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror('间隔无效', '轮询间隔必须是大于 0 的数字(秒)。')
            return False
        try:
            premium = PREMIUM_MODES.index(self.premium_var.get())
        except ValueError:
            premium = 0
        classes = self._norm_csv(self.classes_combo.get())
        nations = self._norm_csv(self.nations_combo.get())
        tiers = self._norm_csv(self.tiers_combo.get())
        blacklist = ','.join('%d' % cd for cd in sorted(self._blacklist))
        valid_cls = set(tag for tag, _ in CLASSES)
        if classes and any(c not in valid_cls for c in classes.split(',')):
            messagebox.showerror('格式无效', '坦克类型必须是: ' +
                                 '/'.join(tag for tag, _ in CLASSES))
            return False
        for label, csv, lo, hi in (('国家', nations, 0, 10),
                                   ('等级', tiers, 1, 10)):
            vals = csv.split(',') if csv else []
            if any(not x.isdigit() or not lo <= int(x) <= hi for x in vals):
                messagebox.showerror(
                    '格式无效', '%s必须是 %d~%d 的数字ID, 逗号分隔。'
                    % (label, lo, hi))
                return False
        text = CONFIG_TEMPLATE.format(
            key=key, interval='%g' % interval, premium=premium,
            classes=classes, nations=nations, tiers=tiers,
            blacklist=blacklist)
        try:
            with open(CONFIG, 'w', encoding='utf-8') as fp:
                fp.write(text)
        except OSError as exc:
            messagebox.showerror('保存失败', '无法写入 %s\n%r' % (CONFIG, exc))
            return False
        self.log('配置已保存: %s' % CONFIG)

        # 同步到游戏 res_mods, 运行中的游戏会自动热读取
        game_root = self.game_root_var.get().strip()
        if game_root and os.path.exists(os.path.join(game_root, 'paths.xml')):
            version = self.version_var.get().strip() or detect_version(game_root)
            if version:
                target = os.path.join(game_root, 'res_mods', version,
                                      'gui', 'mods', 'randomVehicle.xml')
                try:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.copyfile(CONFIG, target)
                    self.log('配置已同步到游戏: %s' % target)
                    self.log('运行中的游戏约 1 秒内自动读取, 无需重启。')
                except OSError as exc:
                    self.log('[警告] 同步配置到游戏失败: %r' % (exc,))
        else:
            self.log('游戏目录无效, 仅更新了仓库配置文件。')
        return True

    def _on_save_config(self):
        if self._save_config():
            messagebox.showinfo(
                '已保存',
                '配置已保存。\n若游戏正在运行, 约 1 秒内自动生效, 无需重启。')

    def _on_toggle_autosync(self):
        try:
            if self.autosync_var.get():
                path = enable_autostart()
                self.log('已开启开机自动同步: %s' % path)
                self.log('客户端更新换了版本目录后, 几秒内自动补装 MOD。')
            else:
                disable_autostart()
                self.log('已关闭开机自动同步。')
        except Exception as exc:  # noqa: BLE001
            self.autosync_var.set(autostart_enabled())
            messagebox.showerror('设置失败', '%r' % (exc, ))

    # ---------- 安装 ----------

    def _start_install(self):
        if self.worker and self.worker.is_alive():
            return
        game_root = self.game_root_var.get().strip()
        if not game_root or not os.path.isdir(game_root):
            messagebox.showerror('目录无效', '请先设置有效的游戏目录。')
            return
        if not os.path.exists(WOTMOD):
            messagebox.showerror(
                '缺少构建产物',
                '找不到 %s\n\n请先运行 build_wotmod.py --deploy '
                '或 build_and_deploy.bat 生成。' % WOTMOD)
            return
        # paths.xml 是客户端真实加载依据: 探测得到就以它为准, 避免客户端更新后
        # 输入框还留着旧版本号, 把 MOD 装进已经不用的目录
        detected = detect_version(game_root)
        version = self.version_var.get().strip()
        if detected and version != detected:
            if version:
                self.log('[提示] 版本号按 paths.xml 更正: %s -> %s'
                         % (version, detected))
            version = detected
            self.version_var.set(version)
        if not version:
            messagebox.showerror('版本未知', '无法探测客户端版本, 请手动填写。')
            return

        save_settings({'game_root': game_root})
        if not self._save_config():
            return
        self.install_btn.configure(state='disabled')
        self.log('=' * 60)
        self.log('开始安装: 游戏目录=%s  版本=%s' % (game_root, version))
        self.worker = threading.Thread(
            target=self._do_install, args=(game_root, version), daemon=True)
        self.worker.start()

    def _do_install(self, game_root, version):
        try:
            deploy(game_root, version)
            self.log('')
            self.log('安装完成! 共 2 个文件:')
            self.log('  %s' % os.path.join(
                game_root, 'mods', version, 'mod_random_vehicle.wotmod'))
            self.log('  %s' % os.path.join(
                game_root, 'res_mods', version, 'gui', 'mods',
                'randomVehicle.xml'))
            self.log('重启游戏, 进入车库按 F11 随机选车。')
            self.root.after(0, lambda: self._on_done(True))
        except Exception as exc:  # noqa: BLE001
            self.log('[失败] %r' % (exc,))
            self.root.after(0, lambda: self._on_done(False))

    def _on_done(self, ok):
        self.install_btn.configure(state='normal')
        if ok:
            self._refresh_vehicles()
            messagebox.showinfo('完成', '安装完成!\n重启游戏后按 F11 随机选车。')
        else:
            messagebox.showerror('失败', '安装失败, 详情见日志窗口。')


def main():
    app = InstallerGUI()
    app.root.mainloop()


if __name__ == '__main__':
    main()
