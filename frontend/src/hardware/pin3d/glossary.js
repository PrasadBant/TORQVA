// Plain-language definitions for the wiring studio. PURE. General electronics vocabulary only: no rig-specific value or measurement is stated here.
export const GLOSSARY = {
  VCC: { term: 'VCC', text: 'The positive supply pin of a module. It must be connected to the voltage that module needs, and nothing else.' },
  GND: { term: 'GND', text: 'Ground, the 0 V reference every signal is measured against. Modules that talk to each other need a shared ground.' },
  '3V3': { term: '3V3 / 3.3 V', text: 'The 3.3 volt supply that powers logic parts. The ESP32-S3 pins work at this level, not at 5 V.' },
  '24V': { term: '24 V', text: 'The higher-voltage supply for the motor circuit. It is kept separate from the 3.3 V logic and can hurt a part that was not made for it.' },
  SDA: { term: 'SDA', text: 'The I2C data line. Bits of data travel on it, one after another.' },
  SCL: { term: 'SCL', text: 'The I2C clock line. It sets the beat that tells the receiver when to read SDA.' },
  I2C: { term: 'I2C', text: 'A two-wire bus (SDA and SCL) on which several modules share the same lines, each with its own address.' },
  SPI: { term: 'SPI', text: 'A fast bus with separate lines for data in, data out, clock and a select line for each device.' },
  MOSI: { term: 'MOSI', text: 'SPI data from the controller to the module (Master Out, Slave In).' },
  MISO: { term: 'MISO', text: 'SPI data from the module back to the controller (Master In, Slave Out).' },
  SCK: { term: 'SCK', text: 'The SPI clock line. The controller drives it to time every data bit.' },
  SS: { term: 'SS / CS', text: 'The select line of an SPI device (slave select or chip select). The module only listens while it is selected.' },
  RST: { term: 'RST', text: 'Reset line. Pulling it to its active level restarts the module.' },
  PWM: { term: 'PWM', text: 'Pulse-width modulation: a signal switched on and off very quickly. The share of time it is on sets, for example, how much power a motor gets.' },
  GPIO: { term: 'GPIO', text: 'A general-purpose input/output pin of the controller. Firmware decides whether it reads or drives a signal.' },
  I2S: { term: 'I2S', text: 'A bus for digital audio: a bit clock, a word-select clock and one data line.' },
  BCLK: { term: 'BCLK', text: 'The I2S bit clock. It times every audio bit.' },
  WS: { term: 'WS', text: 'The I2S word-select line. It marks where one audio sample ends and the next begins.' },
  DIN: { term: 'DIN / SD', text: 'The I2S data line (data in at the controller, serial data from the microphone).' },
  DQ: { term: '1-Wire / DQ', text: 'A one-wire data bus. A single line carries both directions and needs a pull-up resistor.' },
  PULLUP: { term: 'pull-up', text: 'A resistor from a signal line to the supply that holds the line high until something pulls it low.' },
  PULLDOWN: { term: 'pull-down', text: 'A resistor from a signal line to ground that holds the line low until something drives it high.' },
  DECOUPLING: { term: 'decoupling capacitor', text: 'A small capacitor across a module supply that smooths short dips and noise.' },
  EN: { term: 'enable (EN)', text: 'An input that switches a function on or off. Its idle level decides what happens when nothing drives it.' },
  INTERRUPT: { term: 'interrupt', text: 'A signal that makes the controller stop what it is doing for a moment to react to an event, such as a pulse.' },
  BREADBOARD: { term: 'breadboard', text: 'A plastic board with rows of connected holes where parts and jumper wires are plugged in without soldering.' },
  RAIL: { term: 'rail', text: 'A long strip of connected holes along a breadboard edge, used to share power or ground.' },
  JUMPER: { term: 'jumper', text: 'A short wire with pins on both ends that joins two holes or pins.' },
};

// Words in a text that point at a glossary key. Word-boundary matches, case-insensitive; symbols such as 3.3 V are matched as written.
const PATTERNS = [
  ['VCC', /\bVCC\b/i], ['GND', /\b(?:GND|ground)\b/i], ['3V3', /(?:\b3V3\b|\b3\.3\s?V\b)/i], ['24V', /\b24\s?V\b/i],
  ['SDA', /\bSDA\b/i], ['SCL', /\bSCL\b/i], ['I2C', /(?:\bI2C\b|\bI²C\b)/i], ['SPI', /\bSPI\b/i], ['MOSI', /\bMOSI\b/i], ['MISO', /\bMISO\b/i], ['SCK', /\bSCK\b/i],
  ['SS', /(?:\bSS\b|\bCS\b)/i], ['RST', /\bRST\b/i], ['PWM', /\bPWM\b/i], ['GPIO', /\bGPIO\b/i], ['I2S', /(?:\bI2S\b|\bI²S\b)/i], ['BCLK', /\bBCLK\b/i],
  ['WS', /\bWS\b/], ['DIN', /(?:\bDIN\b|\bSD\b)/], ['DQ', /(?:\b1-Wire\b|\bDQ\b)/i], ['PULLUP', /\bpull-?up\b/i], ['PULLDOWN', /\bpull-?down\b/i],
  ['DECOUPLING', /\bdecoupling\b/i], ['EN', /(?:\bEN\b|\benable\b|\b[RL]_EN\b)/], ['INTERRUPT', /\binterrupt\b/i], ['BREADBOARD', /\bbreadboard\b/i], ['RAIL', /\brails?\b/i], ['JUMPER', /\bjumpers?\b/i],
];

/** The glossary keys that occur in a string (word-boundary match), in glossary order. */
export function termsIn(text) {
  const t = String(text ?? '');
  if (!t) return [];
  return PATTERNS.filter(([, re]) => re.test(t)).map(([k]) => k);
}
