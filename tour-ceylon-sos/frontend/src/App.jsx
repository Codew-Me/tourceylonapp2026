import { useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { session } from './api'
import DashboardChrome from './components/DashboardChrome'
import { APP, ON_DEVICE } from './hostLinks'
import TouristLayout from './tourist/TouristLayout'
import TouristDashboard from './tourist/TouristDashboard'
import SafetyCard from './tourist/SafetyCard'
import PoliceLogin from './police/PoliceLogin'
import PoliceDashboard from './police/PoliceDashboard'
import IncidentPage from './police/IncidentPage'
import ImmigrationPage from './police/ImmigrationPage'

function hostedGuestToken() {
  try {
    const profile = JSON.parse(localStorage.getItem('tc-me') || 'null')
    if (!profile?.email) return null
    const body = btoa(unescape(encodeURIComponent(JSON.stringify({
      name: profile.name || 'Traveller',
      email: profile.email,
      phone: profile.phone || '',
      nationality: profile.nationality || '',
      passport: profile.passport || '',
      language: profile.language || 'en',
    })))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
    return `hosted.${body}`
  } catch {
    return null
  }
}

function AccountGate({ children }) {
  const [ready, setReady] = useState(() => {
    if (new URLSearchParams(window.location.search).get('handoff')) return false
    if (session.get('tourist')) return true
    if (!ON_DEVICE) {
      const guest = hostedGuestToken()
      if (guest) {
        session.set('tourist', guest)
        return true
      }
    }
    return true
  })
  useEffect(() => {
    const handoff = new URLSearchParams(window.location.search).get('handoff')
    if (!handoff) {
      if (!session.get('tourist') && !ON_DEVICE) {
        const guest = hostedGuestToken()
        if (guest) session.set('tourist', guest)
      }
      return undefined
    }
    let cancelled = false
    fetch('/api/auth/handoff', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: handoff }),
    }).then(async (r) => {
      const data = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(data.error || 'handoff')
      session.set('tourist', data.token)
      const url = new URL(window.location.href)
      url.searchParams.delete('handoff')
      window.history.replaceState({}, '', url.pathname + url.search + url.hash)
      if (!cancelled) setReady(true)
    }).catch(() => {
      const guest = hostedGuestToken()
      if (guest) {
        session.set('tourist', guest)
        if (!cancelled) setReady(true)
        return
      }
      session.clear('tourist')
      window.location.replace(`${APP}#/sos`)
    })
    return () => { cancelled = true }
  }, [])
  if (!ready) return <p className="muted" style={{ padding: 28 }}>Opening your TourCeylon account…</p>
  return children
}

function Guard({ role, children }) {
  if (!session.get(role)) {
    if (role === 'police') return <Navigate to="/police/login" replace />
    if (!ON_DEVICE) {
      const guest = hostedGuestToken()
      if (guest) {
        session.set('tourist', guest)
        return children
      }
    }
    window.location.replace(`${APP}#/sos`)
    return null
  }
  return children
}

export default function App() {
  return (
    <AccountGate>
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />
      <Route element={<DashboardChrome><Guard role="tourist"><TouristLayout /></Guard></DashboardChrome>}>
        <Route path="/" element={<TouristDashboard />} />
        <Route path="/safety-card" element={<SafetyCard />} />
      </Route>
      <Route path="/police/login" element={<PoliceLogin />} />
      <Route path="/police" element={<Guard role="police"><PoliceDashboard /></Guard>} />
      <Route path="/police/immigration" element={<Guard role="police"><ImmigrationPage /></Guard>} />
      <Route path="/police/incidents/:id" element={<Guard role="police"><IncidentPage /></Guard>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </AccountGate>
  )
}
