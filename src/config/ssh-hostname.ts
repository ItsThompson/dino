export function sshHostname(destination: string): string {
  return destination.slice(destination.lastIndexOf('@') + 1).toLowerCase();
}
