-- lua_snapshot.lua
-- Atomically: check last_stream_id -> seq++ -> HSET snap:{id} + PUBLISH md:live:{id}
-- Called from processor with: KEYS[1]=snap:{instrument_id}, KEYS[2]=md:live:{instrument_id}
-- ARGV[1]=entry_id, ARGV[2]=json_quote

local snap_key = KEYS[1]
local channel = KEYS[2]
local entry_id = ARGV[1]
local quote_json = ARGV[2]

-- Get last_stream_id and seq from hash
local last_stream_id = redis.call('HGET', snap_key, 'last_stream_id')
local seq = tonumber(redis.call('HGET', snap_key, 'seq') or '0')

-- Idempotent crash replay: only process if entry_id > last_stream_id
if last_stream_id and entry_id <= last_stream_id then
    return {0, 'duplicate'}
end

-- Increment sequence
seq = seq + 1

-- Parse quote to update seq in JSON
local quote = cjson.decode(quote_json)
quote.seq = seq

-- Update hash atomically
redis.call('HSET', snap_key, 'last_stream_id', entry_id, 'seq', seq, 'quote', cjson.encode(quote))

-- Publish to live channel
redis.call('PUBLISH', channel, cjson.encode(quote))

return {1, seq}
