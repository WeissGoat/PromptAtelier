// 没有预览或历史图时，用来源名决定配色和构图，同一组在所有尺寸下都能辨认。
const palettes = [
  ["#194362", "#4fa69a", "#96d9bb", "#ffe0a2", "#142a47"],
  ["#713155", "#e96f67", "#feb779", "#fff1b4", "#301f46"],
  ["#363479", "#7563ce", "#9aacf0", "#f6e3ad", "#1c1f4d"],
  ["#13536a", "#2e89ac", "#88cee2", "#ffda85", "#0f2843"],
  ["#953846", "#d95d47", "#f0a576", "#f9ebb7", "#3b202d"],
  ["#385556", "#64917e", "#bbd6a4", "#fff0c1", "#172f34"],
  ["#605091", "#ae6f9e", "#efadad", "#ffe4ba", "#332445"],
  ["#48496d", "#c88468", "#eac18f", "#fff1c3", "#252740"],
];

function hash(name: string) {
  let number = 73;
  for (let i = 0; i < name.length; i++) number = Math.imul(number ^ name.charCodeAt(i), 16777619);
  return (number ^ (number >>> 15)) >>> 0;
}

function Scene({ colors, seed }: { colors: string[]; seed: number }) {
  const [sky, mid, light, sun, ink] = colors;
  const x = 64 + seed % 75;
  const y = 76 + seed % 27;
  switch ((seed >>> 9) % 5) {
    case 0:
      return (
        <>
          <circle cx={x} cy={y} r="56" fill={sun} />
          <path d="M0 115L46 89L94 126L148 67L200 119V250H0Z" fill={light} />
          <path d="M0 154L46 89L31 131L60 126L94 138L148 67L134 108L169 126L200 94V250H0Z" fill={mid} />
          <path d="M0 110L76 174L126 151L200 117V250H0Z" fill={sky} />
          <path d="M0 185Q89 173 200 132V250H0Z" fill={ink} />
        </>
      );
    case 1:
      return (
        <g fill="none" stroke={light}>
          <circle cx={x} cy="109" r="109" opacity=".28" />
          <circle cx={x} cy="109" r="88" opacity=".45" />
          <g transform={`rotate(-28 ${x} 109)`}>
            <ellipse cx={x} cy="109" rx="113" ry="24" />
            <circle cx={x} cy="109" r="61" fill={mid} stroke="none" />
            <path d={`M${x-61} 109a61 61 0 0 1 122 0q-20 -53 -122 0`} fill={sun} stroke="none" />
            <path d={`M${x-113} 109a113 24 0 0 0 226 0`} stroke={sun} strokeWidth="5" />
            <circle cx={x+84} cy="135" r="8" fill={sun} stroke="none" />
          </g>
        </g>
      );
    case 2:
      return (
        <>
          <circle cx={x} cy={y} r="46" fill={sun} />
          <g fill={mid}>
            {Array.from({ length: 13 }, (_, i) => <rect key={i} x={i * 16} y={80 + ((seed >>> i) % 59)} width="15" height="170" />)}
          </g>
          <path d="M0 103H31V144H51V121H71V162H94V107H121V155H161V124H200V250H0Z" fill={sky} />
          <path d="M100 108V95H103V108M106 108V87H108V108" fill={sky} />
          <path d="M5 118H27M5 124H27M99 120H117M99 126H117M99 138H117M167 135H195M167 141H195" stroke={sun} strokeWidth="2" strokeDasharray="4 3" />
          <path d="M0 166H18V143H46V159H66V177H140V124H152V163H192V153H200V250H0Z" fill={ink} />
        </>
      );
    case 3:
      return (
        <>
          <path d="M18 222V110A82 82 0 0 1 182 110V222" fill={mid} />
          <path d="M39 211V112A61 61 0 0 1 161 112V211" fill={light} />
          <path d="M59 202V114A41 41 0 0 1 141 114V202" fill={sun} />
          <path d="M0 194L200 121V250H0Z" fill={sky} />
          <path d="M0 120L200 202V250H0Z" fill={ink} />
          <path d="M101 158L127 168L33 207H3Z" fill={mid} />
        </>
      );
    default:
      return (
        <>
          <circle cx={x} cy={y} r="52" fill={sun} />
          {[0, 1, 2, 3, 4].map((i) => (
            <g key={i} transform={`translate(0 ${i*22})`}>
              <path d="M-25 105Q22 64 91 102T230 84V250H-25Z" fill={[light, mid, sky, mid, ink][i]} />
              <path d="M-25 111Q22 70 91 108T230 90M-25 117Q22 76 91 114T230 96" fill="none" stroke={sun} opacity=".52" />
            </g>
          ))}
        </>
      );
  }
}

export function NodePoster({ id, label, member = false }: { id: string; label: string; member?: boolean }) {
  const seed = hash(id);
  const colors = palettes[seed % palettes.length];
  const frame = member && label.match(/^(\d{1,3})_\d{8}[_\d]*$/);
  const name = frame ? "#" + frame[1].padStart(2, "0") : label.replace(/^(?:stn?|pn|action|story|danbooru|artist|character|clothing)_/i, "").replace(/_+/g, " ");
  return (
    <span className={member ? "node-poster node-poster-member" : "node-poster"}
      role="img" aria-label={label + (member ? " 没有预览图" : " 图形封面")}>
      <svg aria-hidden="true" viewBox="0 0 200 250" preserveAspectRatio="xMidYMid slice">
        <rect width="200" height="250" fill={colors[0]} />
        <path d="M25 66h12m-6 -6v12M161 49h7m-3.5 -3.5v7M129 19h5m-2.5 -2.5v5" stroke={colors[3]} strokeWidth="1.4" />
        <g transform={seed & 32 ? "translate(200 0) scale(-1 1)" : undefined}><Scene colors={colors} seed={seed} /></g>
      </svg>
      <span className="node-poster-caption">
        <span className={name.length > 15 ? "node-poster-name long" : "node-poster-name"}>{name}</span>
      </span>
    </span>
  );
}
