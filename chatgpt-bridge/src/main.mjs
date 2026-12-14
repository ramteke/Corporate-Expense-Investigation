import { app, safeStorage, shell } from 'electron';
import { createServer } from 'node:http';
import { randomBytes, randomUUID, createHash, timingSafeEqual } from 'node:crypto';
import { readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { createRemoteJWKSet, jwtVerify } from 'jose';

const AUTH_BASE = 'https://auth.openai.com';
const RESOURCE = 'https://api.openai.com/v1';
const PORT = Number(process.env.CHATGPT_BRIDGE_PORT ?? 8765);
const BRIDGE_TOKEN = process.env.CHATGPT_BRIDGE_TOKEN ?? '';
const APP_NAME = 'Corporate Expense Investigation';
const APP_ID = 'corporate-expense-investigation';
const MAX_BODY_BYTES = 64 * 1024;

let connection;
let hostId;
let refreshInFlight;
let connectionError;

function requireEncryption() {
  if (!safeStorage.isEncryptionAvailable()) {
    throw new Error('OS credential encryption is unavailable. ChatGPT sign-in was not started.');
  }
  if (process.platform === 'linux' && safeStorage.getSelectedStorageBackend() === 'basic_text') {
    throw new Error('Electron is using basic_text storage. Configure a secure desktop keyring first.');
  }
}

async function readConnection() {
  try {
    requireEncryption();
    const encrypted = await readFile(join(app.getPath('userData'), 'chatgpt-credentials.bin'));
    return JSON.parse(safeStorage.decryptString(encrypted));
  } catch (error) {
    if (error.code === 'ENOENT') return undefined;
    throw error;
  }
}

async function writeConnection(value) {
  requireEncryption();
  const path = join(app.getPath('userData'), 'chatgpt-credentials.bin');
  const temporary = `${path}.${randomUUID()}.tmp`;
  const encrypted = safeStorage.encryptString(JSON.stringify(value));
  await writeFile(temporary, encrypted, { flag: 'wx' });
  await rename(temporary, path);
}

async function removeConnection() {
  try {
    await unlink(join(app.getPath('userData'), 'chatgpt-credentials.bin'));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  connection = undefined;
  connectionError = undefined;
}

async function getHostId() {
  if (hostId) return hostId;
  const path = join(app.getPath('userData'), 'chatgpt-host-id');
  try {
    hostId = (await readFile(path, 'utf8')).trim();
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  if (!hostId) {
    hostId = `urn:uuid:${randomUUID()}`;
    await writeFile(path, hostId, { flag: 'wx' });
  }
  return hostId;
}

async function discovery() {
  const response = await fetch(`${AUTH_BASE}/.well-known/openid-configuration`);
  if (!response.ok) throw new Error(`OpenID discovery failed (${response.status}).`);
  return response.json();
}

function base64url(bytes) {
  return Buffer.from(bytes).toString('base64url');
}

function safeSession() {
  if (!connection) return { status: 'disconnected', sharing: false, hasAccount: false };
  const needsSignIn = connectionError === 'reauth_required';
  return {
    status: needsSignIn ? 'reauth_required' : 'connected',
    sharing: !needsSignIn && connection.scopes.includes('chatgpt.tokens.use.direct'),
    hasAccount: true,
    ...(connection.email ? { account: connection.email } : {}),
  };
}

async function signIn() {
  requireEncryption();
  const previousConnection = connection;
  const metadata = await discovery();
  const verifier = base64url(randomBytes(48));
  const challenge = base64url(createHash('sha256').update(verifier).digest());
  const state = base64url(randomBytes(32));
  const nonce = base64url(randomBytes(32));
  const callbackServer = createServer();
  callbackServer.listen(0, '127.0.0.1');
  await new Promise((resolve, reject) => {
    callbackServer.once('listening', resolve);
    callbackServer.once('error', reject);
  });
  const address = callbackServer.address();
  const redirectUri = `http://127.0.0.1:${address.port}/auth/callback`;

  const callback = new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('ChatGPT sign-in timed out. Please try again.')), 10 * 60 * 1000);
    callbackServer.on('request', (request, response) => {
      const url = new URL(request.url, redirectUri);
      if (request.method !== 'GET' || url.pathname !== '/auth/callback' || request.headers.host !== `127.0.0.1:${address.port}`) {
        response.writeHead(404).end('Not found');
        return;
      }
      if (url.searchParams.get('state') !== state) {
        response.writeHead(400).end('Sign-in state did not match. Close this tab and try again.');
        clearTimeout(timeout);
        reject(new Error('ChatGPT sign-in state validation failed.'));
        return;
      }
      const oauthError = url.searchParams.get('error');
      if (oauthError) {
        response.writeHead(400, { 'content-type': 'text/plain; charset=utf-8' }).end('Sign-in was not completed. You can close this tab.');
        clearTimeout(timeout);
        reject(new Error(oauthError === 'access_denied' ? 'ChatGPT plan access was not approved.' : `ChatGPT sign-in failed: ${oauthError}`));
        return;
      }
      response.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
      response.end('<!doctype html><title>Sign-in complete</title><p>ChatGPT is connected. You can close this tab and return to the expense investigation app.</p>');
      clearTimeout(timeout);
      resolve({ code: url.searchParams.get('code'), clientId: url.searchParams.get('client_id') });
    });
  });

  const authUrl = new URL('/api/accounts/authorize', AUTH_BASE);
  for (const [key, value] of Object.entries({
    client_id: previousConnection?.clientId ?? 'dynamic_agent_client',
    ext_agent_host_id: await getHostId(),
    response_type: 'code',
    redirect_uri: redirectUri,
    scope: 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct',
    resource: RESOURCE,
    state,
    nonce,
    code_challenge_method: 'S256',
    code_challenge: challenge,
  })) authUrl.searchParams.set(key, value);
  if (previousConnection) {
    authUrl.searchParams.set('id_token_hint', previousConnection.idToken);
    if (previousConnection.email) authUrl.searchParams.set('login_hint', previousConnection.email);
  } else {
    authUrl.searchParams.set('agent_name_hint', APP_NAME);
  }

  try {
    await shell.openExternal(authUrl.href);
    const result = await callback;
    const clientId = result.clientId ?? previousConnection?.clientId;
    if (!result.code || !clientId || clientId === 'dynamic_agent_client') {
      throw new Error('ChatGPT did not return a registered client ID.');
    }

    const tokenResponse = await fetch(metadata.token_endpoint, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        grant_type: 'authorization_code',
        client_id: clientId,
        code: result.code,
        code_verifier: verifier,
        redirect_uri: redirectUri,
        resource: RESOURCE,
      }),
    });
    const tokens = await tokenResponse.json();
    if (!tokenResponse.ok) throw new Error(`ChatGPT token exchange failed (${tokenResponse.status}).`);
    if (typeof tokens.id_token !== 'string' || typeof tokens.access_token !== 'string' || typeof tokens.refresh_token !== 'string') {
      throw new Error('ChatGPT did not grant the required identity and offline access scopes.');
    }

    const jwks = createRemoteJWKSet(new URL(metadata.jwks_uri));
    const { payload } = await jwtVerify(tokens.id_token, jwks, {
      issuer: metadata.issuer,
      audience: clientId,
      nonce,
    });
    const scopes = String(tokens.scope ?? '').split(/\s+/).filter(Boolean);
    if (!scopes.includes('chatgpt.tokens.use.direct')) throw new Error('ChatGPT plan usage permission was not granted.');
    if (typeof payload.sub !== 'string' || !payload.sub) throw new Error('ChatGPT identity token did not include an account subject.');

    connection = {
      clientId,
      idToken: tokens.id_token,
      accessToken: tokens.access_token,
      refreshToken: tokens.refresh_token,
      expiresAt: Date.now() + Number(tokens.expires_in ?? 3600) * 1000,
      scopes,
      issuer: payload.iss,
      subject: payload.sub,
      email: payload.email,
    };
    connectionError = undefined;
    await writeConnection(connection);
    return safeSession();
  } finally {
    callbackServer.close();
  }
}

async function accessToken() {
  if (!connection) connection = await readConnection();
  if (!connection) throw new Error('Sign in with ChatGPT before using this provider.');
  if (!connection.scopes.includes('chatgpt.tokens.use.direct')) throw new Error('ChatGPT plan usage permission is not enabled.');
  if (connection.expiresAt > Date.now() + 60_000) return connection.accessToken;
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const metadata = await discovery();
      const response = await fetch(metadata.token_endpoint, {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          grant_type: 'refresh_token',
          client_id: connection.clientId,
          refresh_token: connection.refreshToken,
          resource: RESOURCE,
        }),
      });
      const tokens = await response.json();
      if (!response.ok) {
        if (response.status === 400 || response.status === 401) connectionError = 'reauth_required';
        throw new Error(`ChatGPT token refresh failed (${response.status}); sign in again if the connection was revoked.`);
      }
      if (typeof tokens.access_token !== 'string' || typeof tokens.refresh_token !== 'string') {
        throw new Error('ChatGPT did not return refreshed access and refresh tokens.');
      }
      let idToken = connection.idToken;
      if (typeof tokens.id_token === 'string') {
        const jwks = createRemoteJWKSet(new URL(metadata.jwks_uri));
        const verified = await jwtVerify(tokens.id_token, jwks, { issuer: metadata.issuer, audience: connection.clientId });
        if (verified.payload.sub !== connection.subject) throw new Error('ChatGPT refreshed a different account identity.');
        idToken = tokens.id_token;
      }
      const next = { ...connection, accessToken: tokens.access_token, refreshToken: tokens.refresh_token, idToken, expiresAt: Date.now() + Number(tokens.expires_in ?? 3600) * 1000 };
      await writeConnection(next);
      connection = next;
      return next.accessToken;
    })().finally(() => { refreshInFlight = undefined; });
  }
  return refreshInFlight;
}

async function listModels() {
  const token = await accessToken();
  const response = await fetch(`${RESOURCE}/models`, { headers: { authorization: `Bearer ${token}` } });
  const body = await response.json();
  if (!response.ok) throw new Error(`ChatGPT model discovery failed (${response.status}).`);
  return { models: (body.models ?? []).filter((model) => model.visibility === 'list' && model.slug).map((model) => ({ id: model.slug, name: model.display_name ?? model.slug })) };
}

async function createResponse(body) {
  if (typeof body.model !== 'string' || typeof body.input !== 'string') throw new Error('model and input are required.');
  const token = await accessToken();
  const response = await fetch(`${RESOURCE}/responses`, {
    method: 'POST',
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
    body: JSON.stringify({
      model: body.model,
      instructions: body.instructions || undefined,
      input: [{ role: 'user', content: body.input }],
      store: false,
      stream: true,
    }),
  });
  if (!response.ok) throw new Error(`ChatGPT request failed (${response.status}).`);
  if (!response.body) throw new Error('ChatGPT response stream was empty.');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  let text = '';
  let completed = false;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    pending += decoder.decode(value, { stream: true });
    const lines = pending.split(/\r?\n/);
    pending = lines.pop() ?? '';
    for (const line of lines) {
      if (!line.startsWith('data: ')) continue;
      const event = JSON.parse(line.slice(6));
      if (event.type === 'response.output_text.delta') text += event.delta;
      if (event.type === 'response.failed' || event.type === 'response.incomplete' || event.type === 'error') throw new Error('ChatGPT response did not complete successfully.');
      if (event.type === 'response.completed') completed = true;
    }
  }
  if (!completed) throw new Error('ChatGPT stream ended before response.completed.');
  return { text };
}

function send(response, status, body) {
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  response.end(JSON.stringify(body));
}

async function readBody(request) {
  let data = '';
  for await (const chunk of request) {
    data += chunk;
    if (Buffer.byteLength(data) > MAX_BODY_BYTES) throw new Error('Request body is too large.');
  }
  return data ? JSON.parse(data) : {};
}

function authorized(request) {
  const provided = Buffer.from((request.headers.authorization ?? '').replace(/^Bearer\s+/i, ''));
  const expected = Buffer.from(BRIDGE_TOKEN);
  return provided.length === expected.length && expected.length >= 32 && timingSafeEqual(provided, expected);
}

await app.whenReady();
process.stdout.write('Starting local ChatGPT bridge...\n');
if (!BRIDGE_TOKEN || Buffer.byteLength(BRIDGE_TOKEN) < 32) {
  throw new Error('Set CHATGPT_BRIDGE_TOKEN to a random value of at least 32 bytes.');
}
requireEncryption();
connection = await readConnection();

const server = createServer(async (request, response) => {
  try {
    const url = new URL(request.url, `http://127.0.0.1:${PORT}`);
    if (!authorized(request)) return send(response, 401, { error: 'unauthorized' });
    if (request.method === 'GET' && url.pathname === '/session') return send(response, 200, safeSession());
    if (request.method === 'POST' && url.pathname === '/session/sign-in') return send(response, 200, await signIn());
    if (request.method === 'DELETE' && url.pathname === '/session') {
      await removeConnection();
      return send(response, 200, safeSession());
    }
    if (request.method === 'GET' && url.pathname === '/models') return send(response, 200, await listModels());
    if (request.method === 'POST' && url.pathname === '/responses') return send(response, 200, await createResponse(await readBody(request)));
    send(response, 404, { error: 'not_found' });
  } catch (error) {
    send(response, 400, { error: error instanceof Error ? error.message : 'request_failed' });
  }
});

server.listen(PORT, '127.0.0.1');
server.on('listening', () => process.stdout.write(`Local ChatGPT bridge listening on 127.0.0.1:${PORT}\n`));
server.on('error', (error) => { process.stderr.write(`ChatGPT bridge failed: ${error.message}\n`); app.quit(); });
app.on('before-quit', () => server.close());
