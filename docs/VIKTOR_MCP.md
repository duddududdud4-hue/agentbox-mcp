# Подключение AgentBox к Viktor (`app.viktor.com`)

Viktor работает в своей среде и управляет вашим ПК, кодом, терминалом, браузером и Blender через MCP-сервер **AgentBox**.

## Если Viktor показывает `reauth_required`
Viktor помечает интеграцию как `reauth_required`, когда сохранённый в нём адрес перестал отвечать: сервер AgentBox остановлен, туннель выключен или сменил URL. Ссылка Cloudflare меняется при каждом запуске, поэтому для Viktor удобнее постоянный адрес. Запустите сервер и, если адрес изменился, обновите URL в интеграции.

## Настройка за 1 минуту

1. **Запустите AgentBox**: откройте `AgentBox.exe` (или `START.bat` после установки из исходников) и запустите сервер.
2. **Включите постоянный туннель (рекомендуется)**:
   - В настройках AgentBox выберите туннель **`ngrok`** и введите свой токен и домен, либо используйте выданный адрес `https://.../mcp` от Cloudflare/Tailscale.
   - Убедитесь, что режим доставки изображений — `auto` или `native` (для Viktor подходит стандартный MCP).
3. **Подключите MCP в Viktor**:
   - Откройте **Integrations → Custom MCP / Add integration** на `https://app.viktor.com/`.
   - URL: текущий публичный адрес `/mcp` со страницы «Подключение» в AgentBox, например `https://name.ngrok-free.app/mcp`.
   - Authentication: **Bearer token** → вставьте Bearer-токен со страницы «Подключение» в AgentBox (или используйте OAuth).
4. **Загрузите лояльный Skill в Viktor**:
   - Откройте **`https://app.viktor.com/skills`** → **Upload a skill**.
   - Загрузите готовый архив **`docs/viktor-agentbox-skill.zip`** (или папку `docs/viktor-skill/` с `SKILL.md`).
   - Скилл настроен специально для Viktor: он не требует лишних 3-цикловых проверок на мелких задачах, работает напрямую через `read_files` / `apply_edits` / `run_command` / `git_diff` и сам экономит токены.
5. **Опционально (чтобы убрать лишние инструменты Blender в проектах с кодом)**:
   - Создайте файл `.agentbox.json` в папке проекта:
     ```json
     {"enabled_groups": ["code", "tasks", "artifacts", "browser"], "disabled_tools": []}
     ```