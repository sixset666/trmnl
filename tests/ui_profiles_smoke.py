"""Проверка настоящего HTML/JS приложения с тестовым IPC, без запуска пользовательского EXE."""

from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
MOCK = r"""
const settings = {server_url:'http://127.0.0.1:8090',poll_interval_sec:5,theme:'light',device_name:'Тест',
  github_repo:'test/test',github_token:'',auto_check_updates:false,hotkeys_enabled:true,hotkeys_extra_shift:false,hotkey_bindings:{}};
function snapshot(id, name, text) { return {profile:id ? {id,name,server_url:settings.server_url}:null,
  settings:structuredClone(settings), lists:[{id:'tasks',title:'Задачи',color:'#2564cf'}],
  todos:text ? [{id:id+'-task',text,list_id:'tasks',important:true,my_day:true,done:false,note:'',steps:[],due_date:null,updated_at:1,created_at:'2026-12-28',pending_sync:false}]:[],
  sync_status:{online:true,syncing:false,pending_count:0,server_url:settings.server_url},
  stats:{rank_level:1,rank_title:'Стажёр',rank_short:'Стажёр',total_completed:0,streak_days:0,next_rank_at:5},
  focus:{active:false,work_sec:1500,remaining_sec:1500}}; }
window.__snapshots={a:snapshot('a','Александр','Только Альфа'),b:snapshot('b','Борис','Только Бета')};
let current=snapshot(null,'','');
let paused=false;
window.__events={};
const keys=[['1','todo','Задачи'],['2','weather','Погода'],['3','2fa','2FA'],['4','dashboard','Обзор'],['5','agent','MCP'],['6','focus','Фокус'],['Right','next','Следующий экран'],['Left','prev','Предыдущий экран'],['R','refresh','Полная очистка']];
function status(){return {supported:true,enabled:current.settings.hotkeys_enabled,extra_shift:current.settings.hotkeys_extra_shift,
 bindings:keys.map(([key,action,label])=>({key,action,label,combo:current.settings.hotkey_bindings[action]??'Ctrl+Alt+'+key,
 registered:current.settings.hotkeys_enabled&&!paused,error:null}))};}
window.__TAURI__={core:{invoke:async(command,args)=>{
 switch(command){
 case 'get_state':return structuredClone(current);
 case 'list_profiles':return Object.values(window.__snapshots).map(s=>s.profile);
 case 'select_profile':current=window.__snapshots[args.id];return structuredClone(current);
 case 'add_profile':current=snapshot('c',args.name,'');window.__snapshots.c=current;return structuredClone(current);
 case 'get_hotkey_status':return status();
 case 'suspend_hotkeys':paused=true;return;
 case 'retry_hotkeys':paused=false;return status();
 case 'update_settings':current.settings=args.settings;return structuredClone(args.settings);
 case 'sync_now':return current.sync_status;
 case 'get_profile_keys':return {profile_token:'TEST_PROFILE',device_token:'TEST_DEVICE',server_url:settings.server_url};
 default:throw new Error('Неожиданный тестовый вызов: '+command);
 }
}},event:{listen:async(name,callback)=>{window.__events[name]=callback;}}};
"""


def main():
    output = ROOT / "data" / "profile-audit"
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="msedge")
        page = browser.new_page(viewport={"width": 1120, "height": 800})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(MOCK)
        page.goto((ROOT / "app/ui/index.html").as_uri())
        expect(page.locator("#profilesModal")).to_be_visible()
        page.get_by_role("button", name="Александр ·").click()
        expect(page.locator("#activeTasksList")).to_contain_text("Только Альфа")
        page.locator("#btnSettings").click()
        key = page.locator('#hotkeysList input[data-action="todo"]')
        key.click()
        page.wait_for_function("document.querySelector('#hotkeysList input[data-action=todo]').dataset.ready === 'true'")
        key.press("Control+Shift+K")
        expect(key).to_have_value("Ctrl+Shift+KeyK")
        page.locator("#btnSaveHotkeys").click()
        expect(key).to_have_value("Ctrl+Shift+KeyK")
        page.locator("#btnProfiles").click()
        page.get_by_role("button", name="Борис ·").click()
        expect(page.locator("#activeTasksList")).to_contain_text("Только Бета")
        expect(page.locator("#activeTasksList")).not_to_contain_text("Альфа")
        page.evaluate("window.__events['data-updated']({payload:window.__snapshots.a})")
        expect(page.locator("#activeTasksList")).to_contain_text("Только Бета")
        page.locator("#btnSettings").click()
        expect(key).to_have_value("Ctrl+Alt+1")
        page.locator("#btnProfiles").click()
        page.get_by_role("button", name="Александр ·").click()
        page.locator("#btnSettings").click()
        expect(key).to_have_value("Ctrl+Shift+KeyK")
        page.locator("#hotkeysTitle").scroll_into_view_if_needed()
        page.screenshot(path=str(output / "desktop.png"))
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#btnProfiles").click()
        page.screenshot(path=str(output / "mobile.png"))
        assert not errors, errors
        browser.close()
    print("UI: выбор A/B/A, персональные привязки, запись сочетания и защита от старого события — OK")


if __name__ == "__main__":
    main()
