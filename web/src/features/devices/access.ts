// An agent and a device, as the server decides it (devices.agent_allows): on when its owner turned it on (agent.json
// `devices`), or - a free agent (not sandboxed) - when the device's own access names this very agent. Pure: tested.

/** How the agent gets the device: by the device's access (its switch is locked on), by its own switch, or not at all. */
export function agentDevice(scope: string[], path: string, sandbox: boolean, devices: string[], id: string): 'access' | 'switch' | '' {
  if (!sandbox && scope.includes(`agent:${path}`)) return 'access'
  return devices.includes(id) ? 'switch' : ''
}
