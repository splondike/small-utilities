#!/bin/sh

if [ "${SBOX_MACHINE_CREATED:-0}" = 1 ] && [ -e "$HOME/.pi/agent/skills" ]; then
    smolvm machine cp "$HOME/.pi/agent/skills/" "$SBOX_MACHINE_NAME:/root/.pi/agent/skills/"
fi
