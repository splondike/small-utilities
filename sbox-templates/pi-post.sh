#!/bin/sh

if [ "${SBOX_MACHINE_CREATED:-0}" = 0 ];then
    exit 0
fi

settings_file=$(mktemp)
trap "rm '$settings_file'" EXIT
cat << EOF > "$settings_file"
{
    "defaultProvider": "openai",
    "defaultModel": "gpt-6-luna",
    "tuiMode": "regular"
}
EOF
smolvm machine cp "$settings_file" "$SBOX_MACHINE_NAME:/root/.pi/agent/settings.json"

if [ -e "$HOME/.pi/agent/skills" ]; then
    smolvm machine cp "$HOME/.pi/agent/skills/" "$SBOX_MACHINE_NAME:/root/.pi/agent/skills/"
fi

if [ -e "$HOME/.pi/agent/mcp.json" ]; then
    smolvm machine cp "$HOME/.pi/agent/mcp.json" "$SBOX_MACHINE_NAME:/root/.pi/mcp.json"
fi
