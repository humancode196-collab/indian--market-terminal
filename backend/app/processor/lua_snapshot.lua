-- lua_snapshot.lua
-- Atomically: check last_stream_id -> seq++ -> cum_volume delta -> HSET snap:{id} + PUBLISH md:live:{id}
-- KEYS[1]=snap:{instrument_id}, KEYS[2]=md:live:{instrument_id}
-- ARGV[1]=entry_id, ARGV[2]=tick_json, ARGV[3]=trade_date (YYYY-MM-DD IST), ARGV[4]=cum_volume ('' if none)

local snap_key = KEYS[1]
local channel = KEYS[2]
local entry_id = ARGV[1]
local tick_json = ARGV[2]
local trade_date = ARGV[3]
local cum_volume_raw = ARGV[4]

-- Idempotent crash replay: only new entries update seq and publish.
local last_stream_id = redis.call('HGET', snap_key, 'last_stream_id')
if last_stream_id and entry_id <= last_stream_id then
    -- Return the original volume delta so candle rebuilds stay exact after a
    -- crash between snapshot write and Postgres commit.
    local stored = redis.call('HGET', snap_key, 'd:' .. entry_id)
    local stored_delta = 0
    if stored then
        stored_delta = tonumber(stored) or 0
    end
    return {0, 'duplicate', stored_delta}
end

local seq = tonumber(redis.call('HGET', snap_key, 'seq') or '0') + 1

-- cum_volume delta from persisted baseline; resets on a new trading day.
-- No baseline or negative delta -> 0.
local delta = 0
if cum_volume_raw ~= '' then
    local cum_volume = tonumber(cum_volume_raw)
    if cum_volume then
        local last_raw = redis.call('HGET', snap_key, 'last_cum_volume')
        local last_date = redis.call('HGET', snap_key, 'last_cum_date')
        local last_vol = nil
        if last_raw then
            last_vol = tonumber(last_raw)
        end
        if last_vol and last_date == trade_date and cum_volume >= last_vol then
            delta = cum_volume - last_vol
        end
        redis.call(
            'HSET', snap_key,
            'last_cum_volume', tostring(cum_volume),
            'last_cum_date', trade_date
        )
    end
end

local quote = cjson.decode(tick_json)
quote.seq = seq
local encoded = cjson.encode(quote)

redis.call(
    'HSET', snap_key,
    'last_stream_id', entry_id,
    'seq', seq,
    'quote', encoded,
    'd:' .. entry_id, tostring(delta)
)

redis.call('PUBLISH', channel, encoded)

return {1, seq, delta}
