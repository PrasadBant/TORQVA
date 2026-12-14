// How each pin signal is drawn in the 2D pin views and the 3D view, and named in their legends. Kept out of PinMapping.jsx so the lazy 3D chunk can use it without
// importing the page that loads it.
// Every class has a colour AND a line style AND a text tag, so none depends on colour alone.
//
// Wire colours are a VISUALISATION CONVENTION, not a claim about the colour of the physical wires on the rig:
//   red = positive power · black = ground · yellow = PWM · green = I²C SDA · blue = I²C SCL · purple = SPI · orange = digital (pulse input, indicator outputs).
// Two signal kinds the convention does not name get their own hue and always their text tag: I²S audio (pink) and 1-Wire (teal). The 24 V motor supply is a deeper red
// drawn as a heavy cable, so it is never confused with the 3.3 V logic supply.

/** One entry per colour category. `hex` is for WebGL and swatches (CSS tokens cannot reach WebGL); `color` is the CSS value of the 2D views. */
export const SIGNAL_CATEGORY = {
  power: { key: 'power', tag: 'Power (+)', hex: '#d32f2f', dash: '', width: 2.4 },
  ground: { key: 'ground', tag: 'Ground', hex: '#1f2124', dash: '', width: 2.4 },
  motor_power: { key: 'motor_power', tag: '24 V motor power', hex: '#a51d17', dash: '', width: 4 },
  pwm: { key: 'pwm', tag: 'PWM / enable', hex: '#e0b000', dash: '', width: 3.6 },
  sda: { key: 'sda', tag: 'I²C SDA (data)', hex: '#2e9d4f', dash: '', width: 2 },
  scl: { key: 'scl', tag: 'I²C SCL (clock)', hex: '#2f6fd1', dash: '', width: 2 },
  spi: { key: 'spi', tag: 'SPI', hex: '#8b4fd8', dash: '7 4', width: 2 },
  digital: { key: 'digital', tag: 'Digital signal', hex: '#ef7d1a', dash: '5 2', width: 2 },
  i2s: { key: 'i2s', tag: 'I²S audio', hex: '#d6458f', dash: '2 3', width: 2.4 },
  onewire: { key: 'onewire', tag: '1-Wire', hex: '#16a3a3', dash: '10 3 2 3', width: 2 },
};
/** Legend order. */
export const CATEGORY_ORDER = ['power', 'ground', 'motor_power', 'pwm', 'sda', 'scl', 'spi', 'digital', 'i2s', 'onewire'];

const CLASS_CATEGORY = { pwm: 'pwm', spi: 'spi', i2s: 'i2s', onewire: 'onewire', pulse: 'digital', gpio_out: 'digital' };
const NET_CATEGORY = { power: 'power', ground: 'ground', motor_power: 'motor_power', motor_ground: 'ground' };

/**
 * The colour category of a firmware signal row (`{ class|cls, signal, pin_name|pinName }`) or of a documented net (`{ kind }`, power / ground / motor_power).
 * I²C splits by role: a signal or pin name with SDA (or DATA) is data (green); any other I²C line is the clock (blue). Every TORQVA I²C row names SDA or SCL.
 */
export function signalCategory(x) {
  if (!x) return SIGNAL_CATEGORY.digital;
  if (x.kind && NET_CATEGORY[x.kind] && x.kind !== 'signal') return SIGNAL_CATEGORY[NET_CATEGORY[x.kind]];
  const cls = x.class || x.cls;
  if (cls === 'i2c') {
    const name = `${x.signal || ''} ${x.pin_name || x.pinName || ''}`.toUpperCase();
    if (/SDA|DATA/.test(name)) return SIGNAL_CATEGORY.sda;
    return SIGNAL_CATEGORY.scl;
  }
  return SIGNAL_CATEGORY[CLASS_CATEGORY[cls]] || SIGNAL_CATEGORY.digital;
}

/** Per signal CLASS (the pin table's class column and legend). I²C has two categories (SDA / SCL), so its class colour is SDA's and its rows use signalCategory. */
export const CLASS_STYLE = {
  i2c: { tag: 'I²C', color: `var(--hw-c1, ${SIGNAL_CATEGORY.sda.hex})`, dash: '', width: 2 },
  spi: { tag: 'SPI', color: `var(--hw-c2, ${SIGNAL_CATEGORY.spi.hex})`, dash: '7 4', width: 2 },
  i2s: { tag: 'I²S', color: `var(--hw-c3, ${SIGNAL_CATEGORY.i2s.hex})`, dash: '2 3', width: 2.4 },
  onewire: { tag: '1-Wire', color: `var(--hw-c4, ${SIGNAL_CATEGORY.onewire.hex})`, dash: '10 3 2 3', width: 2 },
  pwm: { tag: 'PWM / enable', color: `var(--hw-c5, ${SIGNAL_CATEGORY.pwm.hex})`, dash: '', width: 3.6 },
  pulse: { tag: 'Pulse in', color: `var(--hw-c6, ${SIGNAL_CATEGORY.digital.hex})`, dash: '1 4', width: 3 },
  gpio_out: { tag: 'Indicator out', color: `var(--hw-c7, ${SIGNAL_CATEGORY.digital.hex})`, dash: '5 2', width: 1.4 },
};
