'use strict';
// The slice's art and words. No manifest carries a cover or a description
// yet, so each game in the library borrows one of these: by name when it
// matches, otherwise by a hash of its id. When the library has fewer than 12
// games, the rest of these fill the grid as demo tiles.

const CATALOG = [
  {
    key: 'neon-drift', title: 'Neon Drift', genre: 'Racing', players: 2,
    tagline: 'Midnight streets, a borrowed car and one more lap.',
    about: 'Neon Drift is a racer for the hours after midnight. The city only paints its roads ' +
      'once the sun is down, and every street is a ribbon of light you can slide along for ' +
      'as long as your nerve holds. Hold a drift through a whole corner and the grid under ' +
      'you lights up behind you; chain three corners and the music finds another layer. Races ' +
      'are short, two or three minutes, so losing one never costs much. Split the screen with ' +
      'a friend and the city gets wider, with shortcuts that only open when both cars take ' +
      'them together.',
  },
  {
    key: 'peaks-of-aurel', title: 'Peaks of Aurel', genre: 'Exploration', players: 1,
    tagline: 'Climb until the map runs out.',
    about: 'Peaks of Aurel is a slow climbing game about one mountain range and the weather ' +
      'that lives on it. You start in the valley with a rope, a lamp and a notebook. Every ' +
      'ledge you reach gets a line in the notebook, and the lines become your map. There are ' +
      'no enemies and no timer, only the light going down and the cold coming up. Camp early ' +
      'and you will see the ridges turn violet; push on and you might reach the hut on the ' +
      'second peak before dark. A full ascent takes about four hours, spread over as many ' +
      'evenings as you like.',
  },
  {
    key: 'moonlit-tide', title: 'Moonlit Tide', genre: 'Fishing', players: 2,
    tagline: 'A small boat, a big moon and a very patient fish.',
    about: 'Moonlit Tide is a fishing game set on one bay, over one long night. The tide comes ' +
      'in and goes out on a real clock, and the fish move with it, so the same spot is empty ' +
      'at ten and busy at two. Row out, drop a line and listen: every species has its own ' +
      'rhythm on the line, and learning them is most of the game. A second player can take ' +
      'the oars or the lantern. Nothing is ever lost; the bucket keeps what you catch, and the ' +
      'harbour master trades it for better hooks and a louder bell.',
  },
  {
    key: 'blocks-party', title: 'Blocks Party', genre: 'Puzzle', players: 4,
    tagline: 'Four players, one tower, nobody wants the last block.',
    about: 'Blocks Party is a stacking game for up to four players on one couch. Everyone ' +
      'builds the same tower from a shared pile of coloured blocks, taking turns of a few ' +
      'seconds each. Match three of a colour and they pop, which is good for you and usually ' +
      'bad for whoever builds next. The tower wobbles in a way you can read if you watch ' +
      'closely. Rounds last about a minute, and the first to topple the tower twice sits out ' +
      'the next one. There is a calm mode for one player, with no clock and a soft piano ' +
      'instead of a crowd.',
  },
  {
    key: 'ringworld-courier', title: 'Ringworld Courier', genre: 'Adventure', players: 1,
    tagline: 'Parcels delivered anywhere on the ring. Mostly on time.',
    about: 'Ringworld Courier puts you in the pilot seat of a delivery skiff that works the ' +
      'inside of an enormous ring. Gravity points outward, the horizon curves up and away, and ' +
      'every address is a few minutes of flying from the last one. Jobs come in through the ' +
      'radio: fragile cargo, urgent cargo, cargo that is very clearly not what the label says. ' +
      'Fly carefully and the tips pay for a faster engine; fly fast and you meet the ring ' +
      'patrol. The story is told through the people you deliver to, and some of them remember ' +
      'how you treated their parcel last time.',
  },
  {
    key: 'fogwood', title: 'Fogwood', genre: 'Mystery', players: 1,
    tagline: 'The forest is quiet. Something in it is listening.',
    about: 'Fogwood is a quiet mystery set in a pine forest where the fog never fully lifts. ' +
      'A forester has gone missing, and you have her map, her radio and three days. The ' +
      'forest changes a little each night, so the paths you learned yesterday may not lead ' +
      'where they did. Sound matters more than sight here: the radio crackles near things ' +
      'worth finding, and the birds go silent near things worth avoiding. There is no combat. ' +
      'You solve the mystery by noticing, writing down what you notice, and going back to ' +
      'check when the fog thins at dawn.',
  },
  {
    key: 'dune-runner', title: 'Dune Runner', genre: 'Action', players: 1,
    tagline: 'Run the dunes before the wind moves them.',
    about: 'Dune Runner is a running game across a desert that rearranges itself. Every dune ' +
      'is a ramp, a slide or a wall depending on the wind, and the wind changes every few ' +
      'seconds. Read it from the sand blowing off the crests and pick your line. Runs are ' +
      'short and fast, one or two minutes, with a ghost of your best run beside you. Collect ' +
      'water flasks to keep going, and glass beads to unlock new scarves, which do nothing at ' +
      'all except flap beautifully. The daily dune is the same for everyone, so you can ' +
      'compare times with the rest of the house.',
  },
  {
    key: 'shape-shift', title: 'Shape Shift', genre: 'Puzzle', players: 2,
    tagline: 'Turn, slide and fit. Then do it backwards.',
    about: 'Shape Shift is a puzzle game made of tiles, circles and half circles. Each board is ' +
      'a picture that has been cut up and shuffled, and you put it back by rotating and ' +
      'sliding pieces along their rows. The first boards take a minute. The later ones ask you ' +
      'to plan five or six moves ahead, because every slide moves a whole row. A second ' +
      'player can work the columns while you work the rows, which is either very fast or ' +
      'very funny. Every board can be undone one move at a time, so trying something odd ' +
      'never costs anything.',
  },
  {
    key: 'starfield-racer', title: 'Starfield Racer', genre: 'Racing', players: 4,
    tagline: 'The road goes straight to the horizon. Then it keeps going.',
    about: 'Starfield Racer is an arcade racer on a highway that runs between the stars. The ' +
      'road is always straight; what changes is everything around it. Asteroids drift across ' +
      'the lanes, gates open and close in rhythm with the music, and the boost pads only work ' +
      'if you hit them dead centre. Up to four players race on a split screen, each with their ' +
      'own car colour and horn. A race is three laps of about forty seconds. Win and the next ' +
      'track is a little faster; lose and you can retry the same one straight away.',
  },
  {
    key: 'deep-kelp', title: 'Deep Kelp', genre: 'Exploration', players: 1,
    tagline: 'Follow the light down. Mind the eels.',
    about: 'Deep Kelp is an underwater exploration game in a kelp forest off a rocky coast. You ' +
      'are a small orange fish with a big curiosity and a bubble that slowly runs out. The ' +
      'forest gets darker the deeper you go, and the creatures get stranger: lantern shrimp, ' +
      'glass snails, an eel that only moves when you are not looking. Find air pockets to ' +
      'refill your bubble, and shells to open new paths. Everything you discover goes in a ' +
      'field guide you can browse from the pause menu, with a sketch and a note for each ' +
      'creature you have met.',
  },
  {
    key: 'lantern-keep', title: 'Lantern Keep', genre: 'Strategy', players: 2,
    tagline: 'Keep the lantern lit until morning.',
    about: 'Lantern Keep is a defence game for one or two players set in a castle on a hill. ' +
      'Every night the lantern in the high window has to stay lit until dawn, and every night ' +
      'something in the valley wants it out. Spend the evening repairing walls, training ' +
      'guards and stocking oil; spend the night moving between towers to wherever the trouble ' +
      'is. The castle remembers your choices, so a wall you skipped on the third night is ' +
      'still weak on the tenth. A full campaign is twenty nights, and each one takes about ' +
      'fifteen minutes.',
  },
  {
    key: 'petalfall', title: 'Petalfall', genre: 'Rhythm', players: 2,
    tagline: 'Every petal lands on the beat.',
    about: 'Petalfall is a rhythm game played in a garden. A flower opens in the middle of the ' +
      'screen and its petals fall in time with the music; catch each one as it crosses the ' +
      'ring and the garden grows a little more. Miss a few and nothing bad happens, the song ' +
      'just plays on without that flower. There are forty songs, from slow harp pieces to ' +
      'fast folk dances, and three ways to play each one. Two players can share a song, one ' +
      'catching the pink petals and one the gold, and the garden at the end is yours to keep.',
  },
];
