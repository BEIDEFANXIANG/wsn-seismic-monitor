// 极简路由：精确路径 + 方法匹配
export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function createRouter() {
  const table = new Map();
  const add = (method, p, handler) => table.set(`${method} ${p}`, handler);
  return {
    get: (p, h) => add('GET', p, h),
    post: (p, h) => add('POST', p, h),
    match: (method, p) => table.get(`${method} ${p}`) || null,
    paths: () => [...table.keys()],
  };
}

export function parseQuery(urlObj) {
  return urlObj.searchParams;
}

export function num(q, key, def, { min = -Infinity, max = Infinity } = {}) {
  const raw = q.get(key);
  if (raw === null || raw === '') return def;
  const v = Number(raw);
  if (!Number.isFinite(v)) throw new ApiError(400, 'bad_param', `参数 ${key} 必须是数字`);
  return Math.min(max, Math.max(min, v));
}

export function isoParam(q, key) {
  const v = q.get(key);
  if (!v) return null;
  if (!/^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?Z?)?$/.test(v)) {
    throw new ApiError(400, 'bad_param', `参数 ${key} 需为 ISO 日期`);
  }
  const norm = v.length === 10 ? `${v}T00:00:00Z` : (v.endsWith('Z') ? v : `${v}Z`);
  if (Number.isNaN(Date.parse(norm))) {
    throw new ApiError(400, 'bad_param', `参数 ${key} 不是合法日期`);
  }
  return norm;
}
