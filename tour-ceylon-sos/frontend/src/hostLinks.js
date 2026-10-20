const local = typeof window !== 'undefined' &&
  (window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost')

export const ON_DEVICE = local
export const APP = local ? 'http://127.0.0.1:5000/' : '/travel_ai/travel_ai/static/index.html'
export const WELLNESS = local ? 'http://127.0.0.1:5003/' : '/static/wellness/index.html'
export const RISK = local ? 'http://127.0.0.1:5182/' : '/static/risk/index.html'
export const SOS = local ? 'http://localhost:5175/' : '/static/sos/'
export const LOGO = local ? '/logo.png' : '/static/logo.png'
