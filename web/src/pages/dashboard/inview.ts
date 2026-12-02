import * as React from 'react'

/** False while the card is below the fold and has not been seen yet (its animations wait, see index.tsx). */
export const InViewContext = React.createContext(true)
