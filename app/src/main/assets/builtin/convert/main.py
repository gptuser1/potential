"""单位换算。

B2 的验证对象。它只调用 ctx.log 和 ctx.route，不碰 kv / fs / db / http
任何一项——这样当加载链路出问题时，原因一定是加载本身，而不是某个能力
还没实现。B3 之后可以再写一个真正用得上数据能力的扩展。

换算在前端做。后端只提供单位表，这样改换算逻辑不用重载 Python。
"""

GROUPS = [
    {
        "id": "length",
        "name": "长度",
        "units": [
            {"id": "m", "name": "米", "factor": 1},
            {"id": "km", "name": "千米", "factor": 1000},
            {"id": "dm", "name": "分米", "factor": 0.1},
            {"id": "cm", "name": "厘米", "factor": 0.01},
            {"id": "mm", "name": "毫米", "factor": 0.001},
            {"id": "um", "name": "微米", "factor": 0.000001},
            {"id": "in", "name": "英寸", "factor": 0.0254},
            {"id": "ft", "name": "英尺", "factor": 0.3048},
            {"id": "yd", "name": "码", "factor": 0.9144},
            {"id": "mi", "name": "英里", "factor": 1609.344},
            {"id": "nmi", "name": "海里", "factor": 1852},
            {"id": "li", "name": "里", "factor": 500},
            {"id": "zhang", "name": "丈", "factor": 3.3333333},
            {"id": "chi", "name": "尺", "factor": 0.3333333},
            {"id": "cun", "name": "寸", "factor": 0.0333333},
        ],
    },
    {
        "id": "mass",
        "name": "重量",
        "units": [
            {"id": "kg", "name": "千克", "factor": 1},
            {"id": "g", "name": "克", "factor": 0.001},
            {"id": "mg", "name": "毫克", "factor": 0.000001},
            {"id": "t", "name": "吨", "factor": 1000},
            {"id": "lb", "name": "磅", "factor": 0.45359237},
            {"id": "oz", "name": "盎司", "factor": 0.028349523},
            {"id": "jin", "name": "斤", "factor": 0.5},
            {"id": "liang", "name": "两", "factor": 0.05},
        ],
    },
    {
        "id": "temp",
        "name": "温度",
        "kind": "temperature",
        "units": [
            {"id": "c", "name": "摄氏度"},
            {"id": "f", "name": "华氏度"},
            {"id": "k", "name": "开尔文"},
        ],
    },
    {
        "id": "area",
        "name": "面积",
        "units": [
            {"id": "m2", "name": "平方米", "factor": 1},
            {"id": "km2", "name": "平方千米", "factor": 1000000},
            {"id": "cm2", "name": "平方厘米", "factor": 0.0001},
            {"id": "ha", "name": "公顷", "factor": 10000},
            {"id": "mu", "name": "亩", "factor": 666.6666667},
            {"id": "ft2", "name": "平方英尺", "factor": 0.09290304},
            {"id": "acre", "name": "英亩", "factor": 4046.8564224},
        ],
    },
    {
        "id": "data",
        "name": "数据",
        "units": [
            {"id": "B", "name": "字节", "factor": 1},
            {"id": "KB", "name": "KB", "factor": 1024},
            {"id": "MB", "name": "MB", "factor": 1048576},
            {"id": "GB", "name": "GB", "factor": 1073741824},
            {"id": "TB", "name": "TB", "factor": 1099511627776},
            {"id": "KiB", "name": "KiB", "factor": 1024},
            {"id": "MiB", "name": "MiB", "factor": 1048576},
            {"id": "GiB", "name": "GiB", "factor": 1073741824},
        ],
    },
    {
        "id": "time",
        "name": "时间",
        "units": [
            {"id": "s", "name": "秒", "factor": 1},
            {"id": "ms", "name": "毫秒", "factor": 0.001},
            {"id": "min", "name": "分钟", "factor": 60},
            {"id": "h", "name": "小时", "factor": 3600},
            {"id": "d", "name": "天", "factor": 86400},
            {"id": "wk", "name": "周", "factor": 604800},
            {"id": "mo", "name": "月(30天)", "factor": 2592000},
            {"id": "yr", "name": "年(365天)", "factor": 31536000},
        ],
    },
]


def setup(ctx):
    ctx.log.info("单位换算已加载，%d 个分组" % len(GROUPS))
    ctx.route.get("/units", _units)


def _units():
    return {"groups": GROUPS, "version": "1.0.0"}
