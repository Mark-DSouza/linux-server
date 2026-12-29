-- For wrk: wrk --script garage.lua <address> -- <signed requests> <upload|download> <bytes per object>
-- Each connection uploads or downloads one object after another, from a file with
-- a signed path on each line. garage.py makes that file and reads what done() prints.

local threads = 0

function setup(thread)
  thread:set("number", threads)
  threads = threads + 1
end

function init(arguments)
  paths = {}
  for path in io.lines(arguments[1]) do paths[#paths + 1] = path end
  uploads = arguments[2] == "upload"
  size = tonumber(arguments[3])
  local random = io.open("/dev/urandom", "rb")
  math.randomseed(random:read(1):byte() * 256 + number)
  if uploads then data = random:read(size + 65536) end
  random:close()
  count = 0
end

function request()
  count = count + 1
  local path = paths[math.random(#paths)]
  if not uploads then return wrk.format("GET", path) end
  -- The last request is copied by now. Several large ones wouldn't fit in the container's memory.
  if size > 1048576 then collectgarbage() end
  -- Garage stores the same block only once. From another place in the random data,
  -- every block is different.
  local from = count % 65536
  return wrk.format("PUT", path, nil, data:sub(from + 1, from + size))
end

function done(summary, latency)
  local errors = summary.errors
  print(string.format("result %d %d %.0f %.0f %d", summary.requests, summary.duration, latency.mean, latency:percentile(95),
    errors.connect + errors.read + errors.write + errors.status + errors.timeout))
end
