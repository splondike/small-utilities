#!/bin/sh

export OPENAI_API_KEY=$(pass api/openai)
export KAGI_API_KEY=$(pass api/kagi-api)
smolvm machine credentials refresh --name "$SBOX_MACHINE_NAME"
