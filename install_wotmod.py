#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
install_wotmod.py —— 一键安装 MOD 到游戏 / 客户端更新后自动同步
==================================================================
把已构建好的 dist/mod_random_vehicle.wotmod 和配置安装到游戏对应版本目录。
不需要重新编译(安装 dist 里的成品)。

客户端每次小版本更新都会换一个新的 mods/<版本>/ 目录, MOD 就"失效"了。
用 --watch 常驻即可自动跟随: 检测 paths.xml 里的版本号, 发现新版本目录没装
(或装的不是最新产物)就立即补装, 客户端更新后无需再手动重装。

用法:
  python install_wotmod.py                             # 自动定位游戏并安装一次
  python install_wotmod.py --game-root "D:/Games/World_of_Tanks_CN"
  python install_wotmod.py --version 2.4.2.2           # 指定版本(默认从 paths.xml 探测)
  python install_wotmod.py --watch                     # 常驻: 客户端更新后自动补装
  python install_wotmod.py --autostart                 # 开机自动运行 --watch(写启动文件夹)
  python install_wotmod.py --no-autostart              # 取消开机自动同步

也可以直接双击 install_wotmod.bat。
"""

import argparse
import os
import shutil
import sys
import time

from build_wotmod import (CONFIG, DEFAULT_GAME_ROOT, WOTMOD, deploy,
                          detect_version, saved_game_root)

WATCH_INTERVAL = 3.0  # 常驻监听的轮询间隔(秒)
AUTOSTART_NAME = 'random_vehicle_autosync.vbs'
SYNC_LOG = 'mod_random_vehicle.sync.log'


def find_game_root(explicit=None):
    """定位游戏根目录(含 paths.xml)。顺序: 显式参数 > 环境变量 > 安装器保存 > 仓库上级 > 默认。"""
    seen = []

    def add(path):
        if path:
            try:
                path = os.path.abspath(path)
            except (OSError, ValueError):
                return
            if path not in seen:
                seen.append(path)

    add(explicit)
    add(os.environ.get('WOT_GAME_ROOT'))
    add(saved_game_root())
    cur = os.path.dirname(os.path.abspath(__file__))
    for _ in range(6):
        add(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    add(DEFAULT_GAME_ROOT)
    for path in seen:
        if os.path.exists(os.path.join(path, 'paths.xml')):
            return path
    return None


# ---------------------------------------------------------------------------
# 开机自启(启动文件夹里的 vbs, 静默启动 --watch)
# ---------------------------------------------------------------------------
def _startup_dir():
    appdata = os.environ.get('APPDATA')
    if not appdata:
        return None
    return os.path.join(appdata, 'Microsoft', 'Windows', 'Start Menu', 'Programs',
                        'Startup')


def autostart_path():
    d = _startup_dir()
    return os.path.join(d, AUTOSTART_NAME) if d else None


def autostart_enabled():
    p = autostart_path()
    return bool(p and os.path.exists(p))


def enable_autostart():
    """写入启动文件夹脚本, 开机静默运行 --watch。返回脚本路径。"""
    path = autostart_path()
    if not path:
        raise RuntimeError('找不到启动文件夹(APPDATA 未设置)')
    exe = os.path.join(os.path.dirname(sys.executable or ''), 'pythonw.exe')
    if not os.path.exists(exe):
        exe = sys.executable
    script = os.path.abspath(__file__)
    body = ('Set sh = CreateObject("WScript.Shell")\r\n'
            'sh.Run """%s"" ""%s"" --watch --quiet", 0, False\r\n'
            % (exe, script))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        # wscript 按 ANSI 解析 .vbs, 中文路径用 mbcs 才不会乱码
        with open(path, 'w', encoding='mbcs', errors='replace') as fp:
            fp.write(body)
    except (LookupError, UnicodeEncodeError):
        with open(path, 'w', encoding='utf-8') as fp:
            fp.write(body)
    return path


def disable_autostart():
    """删除开机自启脚本。返回是否真的删掉了。"""
    path = autostart_path()
    if path and os.path.exists(path):
        os.remove(path)
        return True
    return False


# ---------------------------------------------------------------------------
# 按当前客户端版本补装(常驻监听用)
# ---------------------------------------------------------------------------
def _newest_deployed_config(game_root):
    """已有版本目录里最新的配置文件(沿用用户当前的筛选/黑名单设置)。"""
    base = os.path.join(game_root, 'res_mods')
    cands = []
    try:
        names = os.listdir(base)
    except OSError:
        return None
    for name in names:
        p = os.path.join(base, name, 'gui', 'mods', 'randomVehicle.xml')
        if os.path.isfile(p):
            try:
                cands.append((os.path.getmtime(p), p))
            except OSError:
                pass
    return max(cands)[1] if cands else None


def _same_size(a, b):
    try:
        return os.path.getsize(a) == os.path.getsize(b)
    except OSError:
        return False


def sync_once(game_root, log=None):
    """确保当前版本目录里有最新产物; 返回本次补装的文件列表(无变化则为空)。"""
    version = detect_version(game_root)
    if not version:
        return []
    changed = []

    dst_mod = os.path.join(game_root, 'mods', version,
                           'mod_random_vehicle.wotmod')
    if not _same_size(dst_mod, WOTMOD):
        os.makedirs(os.path.dirname(dst_mod), exist_ok=True)
        shutil.copyfile(WOTMOD, dst_mod)
        changed.append('wotmod -> %s' % dst_mod)

    dst_cfg = os.path.join(game_root, 'res_mods', version, 'gui', 'mods',
                           'randomVehicle.xml')
    if not os.path.exists(dst_cfg):
        src = _newest_deployed_config(game_root) or CONFIG
        os.makedirs(os.path.dirname(dst_cfg), exist_ok=True)
        shutil.copyfile(src, dst_cfg)
        changed.append('config -> %s' % dst_cfg)

    if changed and log:
        for item in changed:
            log(item)
    return changed


def _make_logger(game_root, quiet):
    """变更写 <游戏根>/mod_random_vehicle.sync.log, 便于事后确认是否跟随了版本。"""
    path = os.path.join(game_root, SYNC_LOG)

    def log(msg):
        line = '%s | %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), msg)
        try:
            if os.path.exists(path) and os.path.getsize(path) > 256 * 1024:
                os.remove(path)
            with open(path, 'a', encoding='utf-8') as fp:
                fp.write(line)
        except OSError:
            pass
        if not quiet:
            try:
                print(msg, flush=True)
            except UnicodeEncodeError:
                pass

    return log


def watch(interval=WATCH_INTERVAL, quiet=False, game_root=None):
    """常驻: 客户端更新换了版本目录后自动补装, 不需要再手动重装。"""
    log = None
    current = None
    warned = False
    while True:
        root = game_root or saved_game_root() or find_game_root()
        if not root or not os.path.exists(os.path.join(root, 'paths.xml')):
            if not warned and not quiet:
                print('等待游戏目录(需含 paths.xml): %r' % (root, ), flush=True)
            warned = True
            time.sleep(interval)
            continue
        warned = False
        if log is None or current != root:
            log = _make_logger(root, quiet)
            log('watcher started: interval=%ss root=%s version=%s'
                % (interval, root, detect_version(root)))
            current = root
        try:
            sync_once(root, log)
        except Exception as exc:  # noqa: BLE001
            log('[error] %r' % (exc, ))
        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser(description='一键安装 randomVehicle MOD')
    ap.add_argument('--game-root', default=None, help='游戏根目录(默认自动探测)')
    ap.add_argument('--version', default=None, help='客户端版本号(默认从 paths.xml 探测)')
    ap.add_argument('--watch', action='store_true',
                    help='常驻监听: 客户端更新后自动补装到新版本目录')
    ap.add_argument('--interval', type=float, default=WATCH_INTERVAL,
                    help='监听轮询间隔(秒), 默认 %g' % WATCH_INTERVAL)
    ap.add_argument('--quiet', action='store_true', help='不输出到控制台(后台运行用)')
    ap.add_argument('--autostart', action='store_true', help='开机自动运行 --watch')
    ap.add_argument('--no-autostart', action='store_true', help='取消开机自动同步')
    args = ap.parse_args()

    if args.no_autostart:
        print('已取消开机自动同步' if disable_autostart() else '开机自动同步未启用')
        return 0

    if args.autostart:
        path = enable_autostart()
        print('已启用开机自动同步: %s' % path)
        args.watch = True

    if args.watch:
        try:
            watch(interval=args.interval, quiet=args.quiet,
                  game_root=args.game_root)
        except KeyboardInterrupt:
            pass
        return 0

    root = find_game_root(args.game_root)
    if not root:
        print('[错误] 找不到游戏目录。请用参数指定, 例如:')
        print('  python install_wotmod.py --game-root "D:/Games/World_of_Tanks_CN"')
        return 1
    print('游戏目录: %s' % root)

    if not os.path.exists(WOTMOD):
        print('[错误] 缺少构建产物 %s' % WOTMOD)
        print('       请先运行 build_wotmod.py 生成, 或运行 build_and_deploy.bat')
        return 1
    if not os.path.exists(CONFIG):
        print('[警告] 缺少配置 %s, 将使用默认 F11' % CONFIG)

    version = args.version or detect_version(root)
    if not version:
        print('[错误] 无法从 paths.xml 探测客户端版本, 请用 --version 指定')
        return 1
    print('客户端版本: %s' % version)

    deploy(root, version)
    print('')
    print('安装完成! 共 2 个文件:')
    print('  %s' % os.path.join(root, 'mods', version, 'mod_random_vehicle.wotmod'))
    print('  %s' % os.path.join(root, 'res_mods', version, 'gui', 'mods',
                               'randomVehicle.xml'))
    print('')
    print('提示: 运行 --autostart 开启开机自动同步, 客户端更新后无需再手动重装。')
    print('重启游戏, 进入车库, 按 F11 随机选车。')
    print('改键: 编辑 randomVehicle.xml 里的 <key> 标签, 例如 KEY_F10 / KEY_F12。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
