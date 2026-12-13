import { memo } from 'react'

// Decorative contour lines, deliberately independent of market data.
export const MarketWave = memo(function MarketWave() {
  return <svg className="market-wave" viewBox="0 0 960 240" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id="crest">
        <stop stopColor="#96ceff" stopOpacity="0"/>
        <stop offset=".38" stopColor="#83bdff"/>
        <stop offset=".72" stopColor="#416bfa"/>
        <stop offset="1" stopColor="#79c9ff"/>
      </linearGradient>
      <pattern id="ticks" width="24" height="24" patternUnits="userSpaceOnUse">
        <circle cx="2" cy="2" r=".95" fill="#548af0" opacity=".4"/>
      </pattern>
      <linearGradient id="wash" x2="0" y2="1">
        <stop stopColor="#558afe" stopOpacity=".16"/>
        <stop offset="1" stopColor="#79ccff" stopOpacity="0"/>
      </linearGradient>
    </defs>
    <path fill="url(#ticks)" d="M80 0h880v158H80z"/>
    <path fill="url(#wash)" d="M0 130 Q210 110 360 84 C500 60 535 210 725 60 S900 65 980 58V240H0Z"/>
    <g stroke="url(#crest)" strokeWidth=".85" fill="none">
      {Array.from({length:38},(_,i)=><path key={i} opacity={.74-i*.012}
        d={`M0 ${130+i} C210 ${106-i*1.4} 248 ${116+i} 360 ${84+i*1.25} C500 ${44+i*2.3} ${535+i*4} ${210-i*5} ${725+i*2} ${60+i*2} S914 ${74-i*4} 997 ${36+i*2}`}/>)}
      {Array.from({length:22},(_,i)=><path key={i} opacity=".43"
        d={`M0 ${90+i*2} C270 ${185-i*5} 350 ${150+i*4} 520 ${72+i*2} S730 ${190-i*3} 970 ${-10+i*2}`}/>)}
    </g>
    {[[360,84],[522,72],[725,60],[850,17]].map(([x,y])=><g key={x} transform={`translate(${x} ${y})`}>
      <path d="M0 -44V110" stroke="#6497ff" strokeDasharray="2 4" opacity=".56"/>
      <circle r="6" fill="#619aff" opacity=".18"/>
      <circle r="3.4" fill="#458aff" stroke="white" strokeWidth="1.4"/>
    </g>)}
  </svg>
})
