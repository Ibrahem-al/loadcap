// Runs a Redis Lua script for real (fengari, Lua 5.3; Redis uses 5.1) with redis.call bridged to the harness's exec().
// Not a project dependency: install fengari somewhere (npm install fengari@0.1.4) and run
//   NODE_PATH=<that node_modules> LOADCAP_LUA_VM=$PWD/tests/harness/vercel/luavm.mjs node tests/harness/vercel/harness.mjs
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { lua, lauxlib, lualib, to_luastring, to_jsstring } = require("fengari");
export function makeEval(exec) {
  return function evalLua(script, keys, argv) {
    const L = lauxlib.luaL_newstate(); lualib.luaL_openlibs(L);
    const pushVal = (v) => {
      if (v === null || v === undefined) lua.lua_pushboolean(L, false);
      else if (typeof v === "number") lua.lua_pushinteger(L, Math.trunc(v));
      else if (typeof v === "string") lua.lua_pushstring(L, to_luastring(v));
      else if (Array.isArray(v)) { lua.lua_createtable(L, v.length, 0); v.forEach((x, i) => { pushVal(x); lua.lua_rawseti(L, -2, i + 1); }); }
      else throw new Error("cannot convert " + typeof v);
    };
    lua.lua_createtable(L, 0, 1);
    lua.lua_pushjsfunction(L, (L2) => {
      const n = lua.lua_gettop(L2), args = [];
      for (let i = 1; i <= n; i++) {
        const t = lua.lua_type(L2, i);
        if (t === lua.LUA_TSTRING) args.push(lua.lua_tojsstring(L2, i));
        else if (t === lua.LUA_TNUMBER) args.push(lua.lua_tojsstring(L2, i));
        else return lauxlib.luaL_error(L2, to_luastring("bad redis.call argument type " + t));
      }
      pushVal(exec(args));
      return 1;
    });
    lua.lua_setfield(L, -2, to_luastring("call"));
    lua.lua_setglobal(L, to_luastring("redis"));
    for (const [name, arr] of [["KEYS", keys], ["ARGV", argv]]) {
      lua.lua_createtable(L, arr.length, 0);
      arr.forEach((x, i) => { lua.lua_pushstring(L, to_luastring(String(x))); lua.lua_rawseti(L, -2, i + 1); });
      lua.lua_setglobal(L, to_luastring(name));
    }
    if (lauxlib.luaL_loadstring(L, to_luastring(script)) !== lua.LUA_OK) throw new Error("lua syntax: " + lua.lua_tojsstring(L, -1));
    if (lua.lua_pcall(L, 0, 1, 0) !== lua.LUA_OK) throw new Error("lua error: " + lua.lua_tojsstring(L, -1));
    const conv = (i) => {
      const t = lua.lua_type(L, i);
      if (t === lua.LUA_TNUMBER) return Math.trunc(lua.lua_tonumber(L, i));
      if (t === lua.LUA_TSTRING) return lua.lua_tojsstring(L, i);
      if (t === lua.LUA_TBOOLEAN) return lua.lua_toboolean(L, i) ? 1 : null;
      if (t === lua.LUA_TTABLE) {
        const out = [];
        for (let k = 1; ; k++) { lua.lua_rawgeti(L, i, k); if (lua.lua_isnil(L, -1)) { lua.lua_pop(L, 1); break; } out.push(conv(lua.lua_gettop(L))); lua.lua_pop(L, 1); }
        return out;
      }
      return null;
    };
    return conv(lua.lua_gettop(L));
  };
}
