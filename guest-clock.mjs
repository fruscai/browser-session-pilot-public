import { randomBytes } from 'node:crypto';

export async function captureGuestClock(exchange, session, reference) {
  if (!session?.workspace || !session.session_id || typeof reference !== 'string' || !reference) {
    throw new Error('A fixture session and host clock reference are required.');
  }
  const challenge = randomBytes(16).toString('hex');
  const before = process.hrtime.bigint();
  const sample = await exchange({ name: 'fixture_clock', challenge });
  const after = process.hrtime.bigint();
  if (sample?.workspace !== session.workspace || sample?.session_id !== session.session_id
      || sample?.challenge !== challenge || typeof sample.guest_ns !== 'string'
      || !/^[1-9][0-9]{0,19}$/.test(sample.guest_ns)) {
    throw new Error('Clock reply did not match the assigned fixture session.');
  }
  return {
    workspace: sample.workspace, session_id: sample.session_id, challenge, guest_ns: sample.guest_ns,
    reference, host_before_ns: before.toString(), host_after_ns: after.toString(),
  };
}
