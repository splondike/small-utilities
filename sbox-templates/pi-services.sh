#!/bin/sh

export OPENAI_API_KEY=$(pass api/openai)
smolvm machine credentials refresh --name "$SBOX_MACHINE_NAME"
