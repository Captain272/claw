import type { BuddyState } from '../shared/types'

// Orb — the cursor companion, Siri-style. A small luminous orb that trails the
// pointer and reflects Claw's state by colour + motion. Replaces the literal
// puppy at the cursor (the puppy lives on in the app icon + onboarding); at the
// pointer, an orb reads premium and never janky.
//
// Purely presentational: render inside a `.buddy-char buddy--<state>` wrapper and
// the styles.css "ORB" section drives every animation. No IPC, no timers.
//
//   idle        faint, slow breathe
//   listening   brightens + a pulse ring expands out
//   thinking     a highlight orbits the rim
//   speaking    concentric ripples radiate
//   celebrating quick bright bloom
//   error       dim + grey (also while Claw Core is offline)

export default function Orb({ state }: { state: BuddyState }) {
  return (
    <div className="orb" aria-hidden>
      <span className="orb-glow" />
      <span className="orb-ripple" />
      <span className="orb-ripple orb-ripple--2" />
      <span className="orb-ring" />
      <span className="orb-core">
        <span className="orb-sheen" />
        <span className="orb-orbit" />
      </span>
      {/* thinking: three tiny dots inside, like the notch */}
      <span className="orb-dots"><span /><span /><span /></span>
      {/* speaking: a compact waveform */}
      <span className="orb-wave"><span /><span /><span /><span /><span /></span>
    </div>
  )
}
