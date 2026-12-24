"""Qoder 签名 WASM 的 **wasm-bindgen glue 层**（Python 移植）。

## 这是什么

Qoder 的对话请求不是普通 `Bearer <token>`，而是 `Bearer COSY.<载荷>.<签名>`。
签名只能由官方 `qoder-auth-wasm.wasm`（Rust → wasm-bindgen）算出来。
这个 WASM **不认 JS 对象**，只认 i32 句柄，所以必须由宿主提供一整套"假 JS 运行时"：

- **对象引用表**：`objects[]` + 空闲链（`pushObject` / `takeObject` / `heapObject`）
- **栈指针协议**：`__wbindgen_add_to_stack_pointer(-16)` 开一块 16 字节的"返回区"，
  函数把 `(ptr, len)` 或 `(ptr, isError)` 写进去，宿主按固定偏移读
- **线性内存编解码**：字符串/数组都要先 `writeString` 到 wasm 内存

## 移植依据

逐字段照 `dsh-our-free-model/vendor/jet-hub/pack.js` 的 `createGlue()`
（2026-12-01 用户要求「对照着那个插件做」）。**任何一处的语义偏差都会表现为
Rust panic 或一个语法合法但上游拒收的签名**——所以每个 import 的注释都写了
"它模拟的是 JS 的什么行为"，而不是"它能跑就行"。

## 关键细节（写错就 panic，已踩）

1. `__wbg_getRandomValues_*` 有**两个**，方向相反：
   - `d493...` 把 wasm 内存的 subarray 交给 `crypto.getRandomValues` 填（写内存）
   - `c44a...` 调 `heapObject(x).getRandomValues(heapObject(y))`（调对象）
   写反 → `unreachable`。
2. 对象表初始化：前 1024 项填 `None`，再 push 4 个特殊值
   （`undefined` / `null` / `true` / `false`），`firstFree` 从 `len` 开始。
   JS 里 `index >= 1028` 才回收，因为前 4 个是常量槽。
3. `callString` 读的是 `(stack+0, stack+4)` 与 `(stack+12)`，
   `callPointer` 读的是 `(stack+0)` 与 `(stack+8)`——**两套偏移不同**。
"""
from __future__ import annotations

import os
import struct
import time
from pathlib import Path
from typing import Any, Callable

from wasmtime import Engine, Func, FuncType, Instance, Module, Store

#: wasm 的 import 模块名（wbindgen 按它分组）。
IMPORT_MODULE = "./qoder_auth_wasm_bg.js"

#: 官方客户端版本（xdpool 的 `COSY_VERSION`）。它进签名载荷，不能瞎填。
COSY_VERSION = "1.1.49"

#: 在 JS 里是 `objects.length` 的初始值；前 4 个槽是 undefined/null/true/false 常量。
_OBJECT_TABLE_INITIAL = 1024
#: 前 4 个常量槽占用的下标（1024..1027），回收判定用 `>= 1028`。
_RECLAIM_FLOOR = 1028


class WasmGlueError(RuntimeError):
    """WASM glue 层失败。消息直接给开发者看（含 Rust 的 panic 文本）。"""


#: 最近一次 import 失败（import 名, 异常）。Rust panic 不回传原因，
#: 只能靠它反查"是我们哪个实现崩了"——没有它就只能看到 `unreachable`。
_LAST_IMPORT_FAILURE: tuple[str, Exception] | None = None


def _record_failure(name: str, exc: Exception) -> None:
    global _LAST_IMPORT_FAILURE
    _LAST_IMPORT_FAILURE = (name, exc)


def func_label(detail: Any) -> str:
    """把 wasm 回传的错误对象整理成可读文本（None 不该显示成 "None"）。"""
    if detail is None:
        return "wasm 返回错误但未提供原因（该导出的错误槽为空）"
    return str(detail)


def last_import_failure() -> tuple[str, Exception] | None:
    """取（并清空）最近一次 import 实现里的异常，用于诊断 Rust panic。"""
    global _LAST_IMPORT_FAILURE
    failure = _LAST_IMPORT_FAILURE
    _LAST_IMPORT_FAILURE = None
    return failure


class _Glue:
    """一次性的 WASM 实例 + 对象表 + 内存编解码。"""

    def __init__(self, wasm_path: Path):
        engine = Engine()
        module = Module.from_file(engine, str(wasm_path))
        store = Store(engine)
        self.store = store
        self.memory = None
        # 对象引用表：模拟 JS 侧「wasm 只拿得到 i32 句柄」。
        self.objects: list[Any] = [None] * _OBJECT_TABLE_INITIAL
        self.objects.extend([None, None, True, False])  # undefined/null/true/false
        self.first_free = len(self.objects)
        self.last_length = 0
        imports = self._build_imports(module)
        self.instance = Instance(store, module, imports)
        self.exports = self.instance.exports(store)
        # memory 必须在实例化之后取（imports 里有的回调要用它，那时已赋值）。
        self.memory = self.exports["memory"]

    # ── 对象表 ────────────────────────────────────────────────────────────
    def push_object(self, value: Any) -> int:
        if self.first_free == len(self.objects):
            self.objects.append(len(self.objects) + 1)
        index = self.first_free
        self.first_free = self.objects[index]
        self.objects[index] = value
        return index

    def take_object(self, index: int) -> Any:
        value = self.objects[index]
        if index >= _RECLAIM_FLOOR:
            self.objects[index] = self.first_free
            self.first_free = index
        return value

    def heap_object(self, index: int) -> Any:
        return self.objects[index]

    # ── 内存 ──────────────────────────────────────────────────────────────
    def _mem(self) -> Any:
        return self.memory

    def read_bytes(self, ptr: int, length: int) -> bytes:
        return bytes(self._mem().read(self.store, ptr, ptr + length))

    def read_string(self, ptr: int, length: int) -> str:
        return self.read_bytes(ptr, length).decode("utf-8", "replace")

    def result_string(self, func_name: str, *args: int) -> str:
        """调一个"返回字符串"的导出（形如 `requestresult_url(result)`）。

        🔴 这类导出**不是** `__wbindgen_add_to_stack_pointer` 协议：
        它直接返回 `(ptr, len)` 打包的指针，需要自己拆。
        实测：照 `callString` 那样传 stack 会让 wasm 读到一堆 0，
        最后报 `WasmGlueError: None`（`take_object(0)` 拿到空）。
        """
        raw = int(self.exports[func_name](self.store, *args)) & 0xFFFFFFFF
        if raw == 0:
            return ""
        # wasm-bindgen 的 "string return" 约定：返回值高 32 位是长度、低 32 位是指针。
        ptr = raw & 0xFFFFFFFF
        length = (raw >> 32) & 0xFFFFFFFF
        if length == 0:
            # 有的版本直接返回指针，长度存在内存前 4 字节。
            length = self._i32(ptr)
            ptr += 4
        return self.read_string(ptr, length)

    def write_bytes(self, data: bytes) -> int:
        """把字节写进 wasm 线性内存，返回指针（对应 JS 的 `__wbindgen_export2`）。"""
        alloc = self.exports["__wbindgen_export2"]
        ptr = int(alloc(self.store, len(data), 1)) & 0xFFFFFFFF
        self._mem().write(self.store, data, ptr)
        self.last_length = len(data)
        return ptr

    def write_string(self, text: str) -> int:
        return self.write_bytes(text.encode("utf-8"))

    def free(self, ptr: int, length: int) -> None:
        """对应 JS 的 `__wbindgen_export4`：归还字符串缓冲（失败就算了，不致命）。"""
        try:
            self.exports["__wbindgen_export4"](self.store, ptr, length, 1)
        except Exception:  # noqa: BLE001 [EXC-留痕] 释放失败不该掩盖原始错误
            pass

    # ── 栈协议 ────────────────────────────────────────────────────────────
    def _i32(self, addr: int) -> int:
        raw = self._mem().read(self.store, addr, addr + 4)
        return struct.unpack("<i", raw)[0]

    def call_string(self, invoke: Callable[[int], None]) -> str:
        """对应 JS 的 `callString`：读 `(ptr, len, isError, errorRef@+8)`。"""
        shift = self.exports["__wbindgen_add_to_stack_pointer"]
        stack = int(shift(self.store, -16))
        ptr = 0
        length = 0
        try:
            invoke(stack)
            ptr = self._i32(stack + 0)
            length = self._i32(stack + 4)
            is_error = self._i32(stack + 12)
            if is_error:
                ref = self._i32(stack + 8)
                detail = self.take_object(ref) if ref else "未提供原因"
                raise WasmGlueError(func_label(detail))
            return self.read_string(ptr, length)
        finally:
            shift(self.store, 16)
            if ptr:
                self.free(ptr, length)

    def result_text(self, func_name: str, result_ptr: int) -> str:
        """调 `requestresult_url/body` 这类导出，取回字符串。

        🔴🔴 **参数顺序是 `(stack, ptr)`，与直觉相反**——xdpool 源码里就标了
        `⚠️ 参数顺序：(栈指针, ptr) —— 与直觉相反`。我在这里照着
        `(result, stack)` 传，得到的是 `out of bounds memory access` / 栈上读到垃圾。
        写 wasm-binding 代码时，"谁的参数在前"只能逐字照抄调用方，不能按语义猜。
        """
        shift = self.exports["__wbindgen_add_to_stack_pointer"]
        stack = int(shift(self.store, -16))
        ptr = 0
        length = 0
        try:
            self.exports[func_name](self.store, stack, result_ptr)
            ptr = self._i32(stack + 0)
            length = self._i32(stack + 4)
            if not ptr or length <= 0:
                return ""
            return self.read_string(ptr, length)
        finally:
            shift(self.store, 16)

    def call_pointer(self, invoke: Callable[[int], None]) -> int:
        """对应 JS 的 `callPointer`：读 `(ptr, errorRef@+4, isError@+8)`。"""
        shift = self.exports["__wbindgen_add_to_stack_pointer"]
        stack = int(shift(self.store, -16))
        try:
            invoke(stack)
            ptr = self._i32(stack + 0)
            is_error = self._i32(stack + 8)
            if is_error:
                raise WasmGlueError(str(self.take_object(self._i32(stack + 4))))
            return ptr
        finally:
            shift(self.store, 16)

    def _random_fill_probe(self) -> Any:
        """一个"拿到就填随机数"的可调用对象，兜住 `require('crypto')` 的各种用法。"""

        def fill(view: Any) -> Any:
            count = int(getattr(view, "length", 0) or 0)
            if count and isinstance(view, WasmBytes):
                view.fill(os.urandom(count))
            return view

        return fill

    def _node_crypto_module(self) -> Any:
        """模拟 `require('crypto')`：**单个可调用对象**，同时带方法属性。

        ⚠️ 所有入口都直接落到 `_fill_bytes`，**不经过任何转发**——
        早先写成 `__call__` 里再调自己取来的 `fill`，遇到"取属性→再调用"
        的路径会无限递归（实测把进程挂死）。
        """
        glue = self

        class _Module:
            def __call__(self, view: Any = None) -> Any:
                return glue._fill_bytes(view)

            @property
            def randomFillSync(self):
                return glue._fill_bytes

            @property
            def webcrypto(self):
                return CryptoStub(glue)

            @property
            def randomBytes(self):
                return lambda n: os.urandom(int(n))

        return _Module()

    def _fill_bytes(self, view: Any) -> Any:
        """就地把随机数写进 `view`（WasmBytes 会写回 wasm 内存）。"""
        if view is None:
            return view
        count = int(getattr(view, "length", 0) or 0)
        if count and isinstance(view, WasmBytes):
            view.fill(os.urandom(count))
        return view

    # ── imports ───────────────────────────────────────────────────────────
    def _process_env(self) -> dict[str, Any]:
        """模拟 Node 的 `process`。

        🔴 wasm-bindgen 的 `getrandom` 会探测运行环境：先看 `globalThis.crypto`，
        不行再看 `process.versions.node` 决定走 Node 还是浏览器分支。
        返回**空 dict** 会让它两条路都判断不成，最终 `unreachable`（实测踩到）。
        所以这里必须给出一个可信的 Node 形状。
        """
        return {
            "env": os.environ,
            "versions": {"node": "20.0.0"},
            "version": "v20.0.0",
            "platform": "win32",
            "pid": os.getpid(),
        }

    def _build_imports(self, module: Module) -> list[Func]:
        """按 wasm 实际声明的签名，逐个建 import 函数。

        不硬编码参数个数：wasm 升版时签名可能变，按 `imp.type` 生成才对得上。
        """
        handlers = self._handlers()

        funcs: list[Func] = []
        for imp in module.imports:
            name = imp.name
            handler = handlers.get(name)
            if handler is None:
                raise WasmGlueError(
                    f"未实现的 wasm import：{name}。"
                    "新增 import 说明官方 wasm 升版，必须补实现（否则必然 panic）。"
                )
            params = list(imp.type.params) if hasattr(imp.type, "params") else []
            results = list(imp.type.results) if hasattr(imp.type, "results") else []
            # 🔴 签名必须**原样照 wasm 声明的类型**建，不能一律 i32：
            # `__wbg_now` 的返回是 **f64**（JS 的 Date.now() 是双精度数），
            # 写成 i32 会在实例化时直接报 incompatible import type（实测踩到）。
            signature = FuncType(list(params), list(results))
            returns_value = len(results) > 0

            def wrapper(*args, _handler=handler, _returns=returns_value, _name=name):
                try:
                    value = _handler(*args)
                except WasmGlueError:
                    raise
                except Exception as exc:  # noqa: BLE001 [EXC-留痕]
                    # JS 侧用 guard 把异常丢回 wasm；但**静默吞掉会让定位变难**：
                    # Rust 那边只看到"python exception"，完全不知道是哪个 import。
                    # 所以留一条可诊断的记录（生产走日志，测试可断言）。
                    _record_failure(_name, exc)
                    value = 0
                if not _returns:
                    return None
                return 0 if value is None else value

            funcs.append(Func(self.store, signature, wrapper))
        return funcs

    def _handlers(self) -> dict[str, Callable[..., Any]]:
        """每个 import 的语义。注释写的是"它模拟 JS 的什么行为"。"""

        def get_random_into_wasm(x: int, y: int) -> int:
            """`crypto.getRandomValues(heap().subarray(x, x+y))`：**写 wasm 内存**。"""
            data = os.urandom(y & 0xFFFFFFFF)
            self._mem().write(self.store, data, x & 0xFFFFFFFF)
            return 0

        def get_random_via_object(x: int, y: int) -> int:
            """`heapObject(x).getRandomValues(heapObject(y))`：**调对象方法**。

            注意与上一条方向相反：这里是 x 是 crypto 对象、y 是 Uint8Array 句柄。
            JS 里 `getRandomValues` 会就地把随机数写进那个 Uint8Array；
            我们的 WasmBytes 若是内存视图，就写回内存。
            """
            view = self.heap_object(y)
            count = int(getattr(view, "length", 0) or 0)
            if count and isinstance(view, WasmBytes):
                view.fill(os.urandom(count))
            return 0

        def random_fill_sync(x: int, y: int) -> int:
            """`heapObject(x).randomFillSync(takeObject(y))`。

            注意 JS 原文对 `y` 用的是 **takeObject**（消费掉那个句柄），
            不是 heapObject。我们照抄：取一次、填一次、**立即释放**。
            早先没释放会留下悬空句柄，wasm 侧检测到"没填进去"就重试 →
            与 `cast_bytes` 成对刷屏（实测死循环 400+ 次）。
            """
            target = self.heap_object(x)
            view = self.take_object(y)
            fill = getattr(target, "randomFillSync", None)
            if callable(fill):
                fill(view)
            elif isinstance(view, WasmBytes):
                view.fill(os.urandom(int(view.length or 0)))
            return 0

        def set_index(target: int, key: int, value: int) -> int:
            """`heapObject(a).set(heapObject(e), heapObject(t))`。

            JS 原文：`pushObject(heapObject(a).set(heapObject(e), heapObject(t)))`——
            它**真的调用 set**，再把返回值 push 回去。

            🔴 这里早先只处理了 WasmBytes、对 Map 直接 push None，等于把
            "wasm 往 headers Map 里写键值"这一步整个吞掉了 → 生成的请求
            **headers 全是空的**（2026-12-01 实测：url/body 都对，唯独没有
            Authorization）。
            """
            container = self.heap_object(target)
            key_value = self.heap_object(key)
            value_value = self.heap_object(value)
            if isinstance(container, WasmMap):
                container.set(key_value, value_value)
                # JS 的 Map.set 返回 Map 本身；用不上，push 个占位即可。
                return self.push_object(None)
            if isinstance(container, WasmBytes):
                container.set(key_value, value_value)
                return self.push_object(None)
            return self.push_object(None)

        def call_fn(fn: int, this_ref: int, arg: int) -> int:
            """`heapObject(fn).call(heapObject(this), heapObject(arg))`。

            实测调用形态：`call(require结果, crypto句柄, 字符串句柄)`——
            也就是 wasm 侧在 `require('crypto').randomFillSync('crypto')` 这类**取方法**
            的动作。返回值必须被 push 回去，否则 wasm 拿到 0 之后继续用就崩。

            这里的返回值语义：
            - 目标可调用 → 真的调用它；
            - 目标不可调用 → 返回一个"取方法"的桩（**不要** push None）。
            """
            target = self.heap_object(fn)
            self_arg = self.heap_object(this_ref)
            arg_value = self.heap_object(arg)
            if callable(target):
                try:
                    return self.push_object(target(self_arg, arg_value))
                except TypeError:
                    # 参数形状不对（JS 里 call 不检查 arity）→ 退化成单参/无参调用。
                    for attempt in ((arg_value,), ()):
                        try:
                            return self.push_object(target(*attempt))
                        except Exception:  # noqa: BLE001 [EXC-留痕] 换一种调用形状
                            continue
                    return self.push_object(0)
            # 不可调用：说明它是模块对象，用 `.名字(...)` 的方式取方法。
            if isinstance(arg_value, str) and hasattr(target, "__getattr__"):
                try:
                    return self.push_object(getattr(target, arg_value))
                except AttributeError:
                    pass
            return self.push_object(0)

        def new_with_length(length: int) -> int:
            return self.push_object(WasmBytes(length & 0xFFFFFFFF))

        def subarray(arr_ref: int, begin: int, end: int) -> int:
            arr = self.heap_object(arr_ref)
            if isinstance(arr, WasmBytes):
                return self.push_object(WasmBytes.view(self, arr, begin & 0xFFFFFFFF, end & 0xFFFFFFFF))
            return self.push_object(arr)

        def prototypesetcall(ptr: int, length: int, arr_ref: int) -> int:
            """`Uint8Array.prototype.set.call(heap().subarray(ptr,ptr+len), heapObject(t))`。"""
            source = self.heap_object(arr_ref)
            data = source.to_bytes() if isinstance(source, WasmBytes) else bytes(source)
            self._mem().write(self.store, data, ptr & 0xFFFFFFFF)
            return 0

        def cast_bytes(ptr: int, length: int) -> int:
            """`pushObject(heap().subarray(a, a+e))`：把 wasm 内存段包成 JS 视图。"""
            return self.push_object(WasmBytes.view(self, None, ptr & 0xFFFFFFFF,
                                                   (ptr & 0xFFFFFFFF) + (length & 0xFFFFFFFF)))

        def cast_string(ptr: int, length: int) -> int:
            return self.push_object(self.read_string(ptr, length))

        def throw_error(ptr: int, length: int) -> int:
            raise WasmGlueError(self.read_string(ptr, length))

        def new_error(ptr: int, length: int) -> int:
            return self.push_object(WasmJsError(self.read_string(ptr, length)))

        def is_object(ref: int) -> int:
            return 1 if isinstance(self.heap_object(ref), (dict, list, WasmBytes, dict)) else 0

        def is_string(ref: int) -> int:
            return 1 if isinstance(self.heap_object(ref), str) else 0

        def is_function(ref: int) -> int:
            return 1 if callable(self.heap_object(ref)) else 0

        def is_undefined(ref: int) -> int:
            return 1 if self.heap_object(ref) is None else 0

        def now_ms() -> int:
            # ⚠️ JS 的 Date.now() 是 f64（wasm 声明就是 f64），不能截成 int。
            return float(time.time() * 1000.0)

        def new_map() -> int:
            return self.push_object(WasmMap())

        def length_of(ref: int) -> int:
            value = self.heap_object(ref)
            return int(getattr(value, "length", 0) or 0)

        return {
            "__wbindgen_object_drop_ref": lambda a: (self.take_object(a), 0)[1],
            "__wbindgen_object_clone_ref": lambda a: self.push_object(self.heap_object(a)),
            "__wbindgen_cast_0000000000000001": cast_bytes,
            "__wbindgen_cast_0000000000000002": cast_string,
            "__wbg_set_08463b1df38a7e29": set_index,
            "__wbg_getRandomValues_d49329ff89a07af1": get_random_into_wasm,
            "__wbg_getRandomValues_c44a50d8cfdaebeb": get_random_via_object,
            "__wbg_crypto_38df2bab126b63dc": lambda a: self.push_object(CryptoStub(self)),
            "__wbg_process_44c7a14e11e9f69e": lambda a: self.push_object(self._process_env()),
            "__wbg_versions_276b2795b1c6a219": lambda a: self.push_object({"node": "20.0.0"}),
            # 🔴 `node` 必须返回**字符串**：紧跟其后的 import 是
            # `__wbg___wbindgen_is_string`，它在判断"我们在不在 Node 里"。
            # 返回 True/空 dict 会让 is_string 为假 → 探测链断在半路 → `unreachable`
            # （实测：调用序列里 node 之后立刻出现 is_string(1034)）。
            "__wbg_node_84ea875411254db1": lambda a: self.push_object("20.0.0"),
            # 🔴 `require` 的返回值会被 `is_function` 检查（调用序列实测：
            # require() → is_function(1032) → call(1032, crypto, 字符串)）。
            # 直接返回"填随机数的可调用对象"最简单可靠：当函数调、取 .randomFillSync
            # 都走同一条实现，不会互相递归。
            "__wbg_require_b4edbdcf3e2a1ef0": lambda: self.push_object(self._node_crypto_module()),
            "__wbg_msCrypto_bd5a034af96bcba6": lambda a: self.push_object(CryptoStub(self)),
            "__wbg_randomFillSync_6c25eac9869eb53c": random_fill_sync,
            "__wbg_call_d578befcc3145dee": call_fn,
            "__wbg_new_with_length_9cedd08484b73942": new_with_length,
            "__wbg_length_0c32cb8543c8e4c8": length_of,
            "__wbg_prototypesetcall_3e05eb9545565046": prototypesetcall,
            "__wbg_subarray_0f98d3fb634508ad": subarray,
            "__wbg_new_99cabae501c0a8a0": new_map,
            "__wbg_now_88621c9c9a4f3ffc": now_ms,
            "__wbg_static_accessor_GLOBAL_THIS_a1248013d790bf5f": lambda: self.push_object({"globalThis": True}),
            "__wbg_static_accessor_GLOBAL_f2e0f995a21329ff": lambda: self.push_object({"globalThis": True}),
            "__wbg_static_accessor_SELF_24f78b6d23f286ea": lambda: 0,
            "__wbg_static_accessor_WINDOW_59fd959c540fe405": lambda: 0,
            "__wbg___wbindgen_throw_81fc77679af83bc6": throw_error,
            "__wbg_Error_2e59b1b37a9a34c3": new_error,
            "__wbg___wbindgen_is_object_40c5a80572e8f9d3": is_object,
            "__wbg___wbindgen_is_string_b29b5c5a8065ba1a": is_string,
            "__wbg___wbindgen_is_function_49868bde5eb1e745": is_function,
            "__wbg___wbindgen_is_undefined_c0cca72b82b86f4d": is_undefined,
        }


class WasmBytes:
    """模拟 JS 的 `Uint8Array`（wasm 只认句柄，宿主得自己表示字节数组）。

    🔴 **两种形态，不能混**：
    - **自有**（`new_with_length`）：字节存在自己身上，生命周期归 JS 侧。
    - **内存视图**（`subarray`）：**必须直接读写 wasm 线性内存**，不能拷贝。
      上游 `getRandomValues` 就是往这个视图里写随机数；若这里做成拷贝，
      写入会落在副本上、wasm 内存仍是全零 → 签名算错或 Rust panic。
    """

    def __init__(self, length: int = 0, data: bytes = b""):
        self._data = bytearray(data if data else b"\x00" * length)
        # 视图形态下的（glue, 起始地址），None 表示自有缓冲。
        self._glue: _Glue | None = None
        self._ptr = 0

    def __len__(self) -> int:
        return len(self._data)

    @property
    def length(self) -> int:
        return len(self._data)

    def fill(self, data: bytes) -> None:
        n = min(len(self._data), len(data))
        self._data[:n] = data[:n]
        if self._glue is not None and n:
            # 视图形态：把字节真正写回 wasm 内存。
            self._glue._mem().write(self._glue.store, data[:n], self._ptr)

    def set(self, index: Any, value: Any) -> int:
        return 0

    def to_bytes(self) -> bytes:
        if self._glue is not None:
            return self._glue.read_bytes(self._ptr, self._ptr + len(self._data))
        return bytes(self._data)

    @classmethod
    def view(cls, glue: "_Glue", _arr, begin: int, end: int) -> "WasmBytes":
        """`heap().subarray(begin, end)`：**内存的实时视图**（见类注释）。"""
        span = max(0, end - begin)
        out = cls(data=b"\x00" * span)
        out._glue = glue
        out._ptr = begin
        return out


class CryptoStub:
    """模拟 `globalThis.crypto`。wasm 只用 `getRandomValues`。"""

    def __init__(self, glue: "_Glue"):
        self._glue = glue

    def getRandomValues(self, view: Any) -> Any:  # noqa: N802 - 保持 JS 命名
        return view


class WasmMap:
    """模拟 JS 的 `Map`（wasm 拿它装 header 键值对）。"""

    def __init__(self) -> None:
        self._items: dict[str, str] = {}

    def set(self, key: Any, value: Any) -> None:
        self._items[str(key)] = str(value)

    def to_dict(self) -> dict[str, str]:
        return dict(self._items)


class WasmJsError:
    """模拟 JS 的 `Error`。"""

    def __init__(self, message: str):
        self.message = message

    def __str__(self) -> str:
        return self.message


_GLUE_CACHE: dict[str, _Glue] = {}


def load_glue(wasm_path: Path) -> _Glue:
    """加载（并缓存）WASM 实例。同一进程里构造一次即可，握手是纯计算。"""
    key = str(wasm_path)
    glue = _GLUE_CACHE.get(key)
    if glue is None:
        if not wasm_path.is_file():
            raise WasmGlueError(f"找不到 Qoder 签名模块：{wasm_path}")
        glue = _Glue(wasm_path)
        _GLUE_CACHE[key] = glue
    return glue
