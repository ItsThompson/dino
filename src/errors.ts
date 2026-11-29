export class CancelledError extends Error {
  constructor() {
    super('Canceled. Nothing was rebuilt.');
    this.name = 'CancelledError';
  }
}
