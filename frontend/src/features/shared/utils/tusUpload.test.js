import {
	EXPIRED_MESSAGE,
	REMEMBER_UPLOAD_MS,
	SIGN_IN_MESSAGE,
	UNKNOWN_RESULT_MESSAGE,
	UPLOAD_STATUS,
	createTusUploader,
	fileFingerprint,
} from './tusUpload';

const ENDPOINT = '/fu/tus/';
const CONTENT = 'abcdefghijklmnopqrstuvwxyz'; // 26 bytes, sent in chunks of 10, 10 and 6
const CHUNK_SIZE = 10;
const MEDIA_URL = '/view?m=abc123';

// A tus 1.0 server in memory, reached through tus-js-client's HTTP stack interface.
// `intercept(request)` may return a response to send instead of the server's own.
function createTusServer() {
	const server = {
		uploads: new Map(),
		requests: [],
		intercept: () => null,
		nextId: 1,
		async handle(request) {
			server.requests.push(request);
			const forced = server.intercept(request);
			if (forced) return forced;
			const { method, url, headers, body } = request;
			const path = new URL(url, 'http://localhost').pathname;
			if (method === 'POST') {
				const location = `${ENDPOINT}upload-${server.nextId++}/`;
				server.uploads.set(location, { length: Number(headers['Upload-Length']), text: '' });
				return { status: 201, headers: { Location: location } };
			}
			const upload = server.uploads.get(path);
			if (!upload) return { status: 404 };
			if (method === 'DELETE') {
				server.uploads.delete(path);
				return { status: 204 };
			}
			const done = () => (upload.text.length === upload.length ? { 'X-Media-Url': MEDIA_URL } : {});
			if (method === 'HEAD') {
				return {
					status: 200,
					headers: {
						'Upload-Offset': String(upload.text.length),
						'Upload-Length': String(upload.length),
						...done(),
					},
				};
			}
			if (Number(headers['Upload-Offset']) !== upload.text.length) return { status: 409 };
			upload.text += await body.text();
			return { status: 204, headers: { 'Upload-Offset': String(upload.text.length), ...done() } };
		},
	};
	server.httpStack = {
		getName: () => 'FakeTusServer',
		createRequest(method, url) {
			const request = { method, url, headers: {} };
			let reportSent = () => {};
			return {
				getMethod: () => method,
				getURL: () => url,
				setHeader: (name, value) => {
					request.headers[name] = value;
				},
				getHeader: (name) => request.headers[name],
				setProgressHandler: (handler) => {
					reportSent = handler;
				},
				abort: () => Promise.resolve(),
				getUnderlyingObject: () => null,
				async send(body) {
					request.body = body;
					// Like a browser, the whole body counts as sent before the server answers.
					if (body) reportSent(body.size);
					const response = await server.handle(request);
					if (response.networkError) throw new Error('network error');
					return {
						getStatus: () => response.status,
						getHeader: (name) => response.headers?.[name] ?? null,
						getBody: () => response.body ?? '',
						getUnderlyingObject: () => null,
					};
				},
			};
		},
	};
	return server;
}

function makeFile(text = CONTENT, name = 'clip.mp4') {
	return new File([text], name, { type: 'video/mp4', lastModified: 1700000000000 });
}

// Like a file moved or deleted on disk: the page keeps the File, and reading it fails.
function loseAccess(file) {
	const gone = () => Promise.reject(new DOMException('The file is gone.', 'NotFoundError'));
	file.slice = () => ({ size: 0, arrayBuffer: gone, text: gone });
	return file;
}

function memoryStorage() {
	const entries = new Map();
	return {
		entries,
		get length() {
			return entries.size;
		},
		key: (index) => [...entries.keys()][index] ?? null,
		getItem: (key) => entries.get(key) ?? null,
		setItem: (key, value) => entries.set(key, value),
		removeItem: (key) => entries.delete(key),
	};
}

function setup({ lookup = { uploads: [] }, server = createTusServer(), storage = memoryStorage(), ...options } = {}) {
	const events = [];
	const statuses = [];
	const progress = [];
	const fetchImpl = vi.fn(async () => ({ ok: true, status: 200, json: async () => lookup }));
	const uploader = createTusUploader({
		endpoint: ENDPOINT,
		chunkSize: CHUNK_SIZE,
		retryDelays: [1, 1, 1],
		httpStack: server.httpStack,
		fetchImpl,
		storage,
		getHeaders: () => ({ 'X-CSRFToken': 'token-1' }),
		callbacks: {
			onSubmitted: (id, name) => events.push(['submitted', id, name]),
			onProgress: (id, name, sentBytes, totalBytes) => progress.push([sentBytes, totalBytes]),
			onStatusChange: (id, status, message) => statuses.push([id, status, message]),
			onComplete: (id, name, response) => events.push(['complete', id, response]),
			onError: (id, name, message) => events.push(['error', id, message]),
			onCancel: (id) => events.push(['cancel', id]),
		},
		...options,
	});
	const settled = (status) => vi.waitFor(() => expect(statuses.map((entry) => entry[1])).toContain(status));
	const patches = () => server.requests.filter((request) => request.method === 'PATCH');
	const storedText = () => [...server.uploads.values()].map((upload) => upload.text);
	return { server, uploader, events, statuses, progress, fetchImpl, settled, patches, storedText, storage };
}

describe('createTusUploader', () => {
	it('creates the upload, sends the file in chunks and reports the media URL', async () => {
		const { server, uploader, events, settled, patches, storedText } = setup({ metadata: { is_draft: '1' } });

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect(storedText()).toEqual([CONTENT]);
		expect(patches().map((request) => request.headers['Upload-Offset'])).toEqual(['0', '10', '20']);
		expect(events).toEqual([
			['submitted', 0, 'clip.mp4'],
			['complete', 0, { media_url: MEDIA_URL }],
		]);
		const creation = server.requests[0];
		expect(creation.method).toBe('POST');
		expect(creation.headers['Upload-Metadata']).toContain(`filename ${btoa('clip.mp4')}`);
		expect(creation.headers['Upload-Metadata']).toContain(`is_draft ${btoa('1')}`);
		expect(creation.headers['Upload-Metadata']).toContain('fingerprint ');
	});

	it('sends the current headers and one upload id on every request', async () => {
		let token = 'token-1';
		const { server, uploader, settled } = setup({ getHeaders: () => ({ 'X-CSRFToken': token }) });
		server.intercept = (request) => {
			if (request.method === 'PATCH') token = 'token-2';
			return null;
		};

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect(server.requests.map((request) => request.headers['X-CSRFToken'])).toEqual([
			'token-1',
			'token-1',
			'token-2',
			'token-2',
		]);
		const uploadIds = new Set(server.requests.map((request) => request.headers['X-Upload-Id']));
		expect(uploadIds.size).toBe(1);
		expect([...uploadIds][0]).toBe(uploader.getUuid(0));
	});

	it('names the page account, percent-encoded, on every request', async () => {
		const { server, uploader, fetchImpl, settled } = setup({ account: 'zoë' });

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect(server.requests.map((request) => request.headers['X-Upload-Account'])).toEqual([
			'zo%C3%AB',
			'zo%C3%AB',
			'zo%C3%AB',
			'zo%C3%AB',
		]);
		expect(fetchImpl.mock.calls[0][1].headers['X-Upload-Account']).toBe('zo%C3%AB');
	});

	describe('upload id header', () => {
		const SERVER_ID = '11111111-2222-4333-8444-555555555555';
		const idsOf = (requests) => requests.map((request) => request.headers['X-Upload-Id']);

		it('switches to the id the server gave the upload once it is created', async () => {
			const { server, uploader, settled } = setup();
			server.intercept = (request) => {
				if (request.method !== 'POST') return null;
				const location = `${ENDPOINT}${SERVER_ID}/`;
				server.uploads.set(location, { length: Number(request.headers['Upload-Length']), text: '' });
				return { status: 201, headers: { Location: location } };
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);

			const [creation, ...transfers] = idsOf(server.requests);
			expect(creation).toMatch(/^[0-9a-f-]{36}$/);
			expect(creation).not.toBe(SERVER_ID);
			expect(new Set(transfers)).toEqual(new Set([SERVER_ID]));
			expect(uploader.getUuid(0)).toBe(SERVER_ID);
		});

		it('keeps the server id of an upload that is resumed after a reload', async () => {
			const url = `${ENDPOINT}${SERVER_ID}/`;
			const { server, uploader, settled } = setup({ lookup: { uploads: [{ url, size: 26, offset: 10 }] } });
			server.uploads.set(url, { length: 26, text: CONTENT.slice(0, 10) });

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(new Set(idsOf(server.requests))).toEqual(new Set([SERVER_ID]));
		});
	});

	it('recovers from three separated interruptions without failing the upload', async () => {
		const { server, uploader, events, settled, storedText } = setup();
		const failed = new Set();
		server.intercept = (request) => {
			const offset = request.headers['Upload-Offset'];
			if (request.method !== 'PATCH' || failed.has(offset)) return null;
			failed.add(offset);
			return { status: 503 };
		};

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect([...failed]).toEqual(['0', '10', '20']);
		expect(storedText()).toEqual([CONTENT]);
		expect(events.filter(([name]) => name === 'error')).toEqual([]);
	});

	it('continues from the server offset when the response to a stored chunk is lost', async () => {
		const { server, uploader, settled, patches, storedText } = setup();
		let lost = false;
		server.intercept = (request) => {
			if (request.method !== 'PATCH' || lost) return null;
			lost = true;
			// The server stores the chunk, but the browser never sees the answer.
			return request.body.text().then((text) => {
				server.uploads.get(new URL(request.url, 'http://localhost').pathname).text += text;
				return { networkError: true };
			});
		};

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect(storedText()).toEqual([CONTENT]);
		expect(patches().map((request) => request.headers['Upload-Offset'])).toEqual(['0', '10', '20']);
	});

	it('gives up after the retries are used and reports the server message once', async () => {
		const { server, uploader, events, settled } = setup();
		server.intercept = (request) => (request.method === 'PATCH' ? { status: 503 } : null);

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.FAILED);

		expect(server.requests.filter((request) => request.method === 'PATCH')).toHaveLength(4);
		expect(events.filter(([name]) => name === 'error')).toEqual([['error', 0, 'Upload failed.']]);
	});

	it('does not retry a refusal and shows its message', async () => {
		const { server, uploader, events, settled } = setup();
		server.intercept = (request) =>
			request.method === 'POST' ? { status: 413, body: JSON.stringify({ error: 'Too large.' }) } : null;

		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.FAILED);

		expect(server.requests).toHaveLength(1);
		expect(events.at(-1)).toEqual(['error', 0, 'Too large.']);
	});

	it('retries a failed upload from the bytes the server holds', async () => {
		const { server, uploader, settled, patches, storedText, statuses } = setup();
		let down = true;
		server.intercept = (request) =>
			down && request.method === 'PATCH' && request.headers['Upload-Offset'] === '10' ? { status: 503 } : null;
		uploader.addFiles([makeFile()]);
		await settled(UPLOAD_STATUS.FAILED);
		down = false;
		statuses.length = 0;
		server.requests.length = 0;

		expect(uploader.retry(0)).toBe(true);
		await settled(UPLOAD_STATUS.COMPLETE);

		expect(patches().map((request) => request.headers['Upload-Offset'])).toEqual(['10', '20']);
		expect(storedText()).toEqual([CONTENT]);
	});

	describe('resume after a reload', () => {
		it('continues the upload the server reports for the reselected file', async () => {
			const file = makeFile();
			const context = setup({ lookup: { uploads: [{ url: `${ENDPOINT}upload-9/`, size: 26, offset: 10 }] } });
			context.server.uploads.set(`${ENDPOINT}upload-9/`, { length: 26, text: CONTENT.slice(0, 10) });

			context.uploader.addFiles([file]);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.server.requests.map((request) => request.method)).toEqual(['HEAD', 'PATCH', 'PATCH']);
			expect(context.patches().map((request) => request.headers['Upload-Offset'])).toEqual(['10', '20']);
			expect(context.storedText()).toEqual([CONTENT]);
			const lookupUrl = new URL(context.fetchImpl.mock.calls[0][0], 'http://localhost');
			expect(lookupUrl.searchParams.has('is_draft')).toBe(false);
			expect(lookupUrl.pathname).toBe(ENDPOINT);
			expect(Object.fromEntries(lookupUrl.searchParams)).toEqual({
				filename: 'clip.mp4',
				total_size: '26',
				fingerprint: await fileFingerprint(file),
			});
		});

		it('finishes without sending bytes when the server already holds the whole file', async () => {
			const context = setup({ lookup: { uploads: [{ url: `${ENDPOINT}upload-9/`, size: 26, offset: 26 }] } });
			context.server.uploads.set(`${ENDPOINT}upload-9/`, { length: 26, text: CONTENT });

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.patches()).toEqual([]);
			expect(context.events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
		});

		it('looks up a draft upload as a draft, so it never resumes a non-draft upload', async () => {
			const context = setup({ metadata: { is_draft: '1' } });

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			const lookupUrl = new URL(context.fetchImpl.mock.calls[0][0], 'http://localhost');
			expect(lookupUrl.searchParams.get('is_draft')).toBe('1');
		});

		it('uploads from the start when the lookup fails', async () => {
			const context = setup();
			context.fetchImpl.mockRejectedValue(new Error('offline'));

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.server.requests[0].method).toBe('POST');
			expect(context.storedText()).toEqual([CONTENT]);
		});

		it('gives a different fingerprint to a file with other content of the same size', async () => {
			const first = await fileFingerprint(makeFile());
			const second = await fileFingerprint(makeFile(CONTENT.toUpperCase()));

			expect(first).toMatch(/^[0-9a-f]{64}$/);
			expect(second).not.toBe(first);
		});
	});

	describe('the same file selected twice', () => {
		// Holds every PATCH, so the first copy is still uploading when the second is added.
		function holdTransfers(server) {
			const handle = server.handle;
			let release;
			const released = new Promise((resolve) => {
				release = resolve;
			});
			server.handle = async (request) => {
				if (request.method === 'PATCH') await released;
				return handle(request);
			};
			return release;
		}

		async function addTwice(context) {
			const release = holdTransfers(context.server);
			context.uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(context.server.uploads.size).toBe(1));
			context.uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(context.server.uploads.size).toBe(2));
			release();
			await vi.waitFor(() => expect(context.events.filter(([name]) => name === 'complete')).toHaveLength(2));
		}

		it('gives the second copy its own upload when the server reports the first as unfinished', async () => {
			const context = setup();
			context.fetchImpl.mockImplementation(async () => ({
				ok: true,
				status: 200,
				json: async () => ({
					uploads: [...context.server.uploads]
						.filter(([, upload]) => upload.text.length < upload.length)
						.map(([url]) => ({ url })),
				}),
			}));

			await addTwice(context);

			expect(context.storedText()).toEqual([CONTENT, CONTENT]);
			expect(context.server.requests.filter((request) => request.method === 'POST')).toHaveLength(2);
		});

		it('gives the second copy its own upload when only the browser remembers the first', async () => {
			const context = setup();

			await addTwice(context);

			expect(context.storedText()).toEqual([CONTENT, CONTENT]);
		});
	});

	describe('sign-in recovery', () => {
		it('waits for sign-in on 401 without using retries, then continues from the server offset', async () => {
			const { server, uploader, events, statuses, settled, patches, storedText } = setup();
			let signedIn = true;
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10' && signedIn) {
					signedIn = false;
				}
				return signedIn ? null : { status: 401 };
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.AWAITING_SIGN_IN, SIGN_IN_MESSAGE]);
			expect(patches()).toHaveLength(2);
			expect(events.filter(([name]) => name === 'error')).toEqual([]);

			signedIn = true;
			server.intercept = () => null;
			statuses.length = 0;
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(storedText()).toEqual([CONTENT]);
			expect(server.uploads.size).toBe(1);
		});

		it('waits for the page account while another account is signed in, then continues the same upload', async () => {
			const OTHER_ACCOUNT_MESSAGE =
				'You are signed in to another account. Sign in again as owner in another tab, then continue this upload.';
			const { server, uploader, events, statuses, settled, storedText } = setup({ account: 'owner' });
			let signedInAs = 'owner';
			let switched = false;
			server.intercept = (request) => {
				if (!switched && request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') {
					switched = true;
					signedInAs = 'other';
				}
				return signedInAs === 'owner'
					? null
					: { status: 401, headers: { 'X-Upload-Sign-In': 'other-account' } };
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.AWAITING_SIGN_IN, OTHER_ACCOUNT_MESSAGE]);

			statuses.length = 0;
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.AWAITING_SIGN_IN, OTHER_ACCOUNT_MESSAGE]);

			signedInAs = 'owner';
			statuses.length = 0;
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(storedText()).toEqual([CONTENT]);
			expect(server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
			expect(events.filter(([name]) => name === 'error')).toEqual([]);
		});

		it('shows an upload that expired during the sign-in wait as expired, and starts nothing by itself', async () => {
			const { server, uploader, statuses, settled } = setup();
			let signedIn = true;
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') signedIn = false;
				return signedIn ? null : { status: 401 };
			};
			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			server.intercept = (request) => (request.method === 'HEAD' ? { status: 410 } : null);
			statuses.length = 0;
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.EXPIRED);

			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.EXPIRED, EXPIRED_MESSAGE]);
			expect(server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
		});

		it('never starts a second upload when the server refuses the offset check', async () => {
			const { server, uploader, statuses, settled } = setup();
			let gone = false;
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10' && !gone) {
					gone = true;
					return { status: 503 };
				}
				return gone && request.method === 'HEAD' ? { status: 410 } : null;
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.EXPIRED);

			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.EXPIRED, EXPIRED_MESSAGE]);
			expect(server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
		});

		it('says the media may exist when the completion failed on the server', async () => {
			const { server, uploader, statuses, settled } = setup();
			let failed = false;
			server.intercept = (request) => {
				// The last byte arrives, creating the media fails, and the session ends as failed.
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '20') {
					failed = true;
					return { status: 500 };
				}
				if (failed && request.method === 'HEAD') {
					return { status: 410, headers: { 'X-Upload-Result': 'unknown' } };
				}
				return null;
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.EXPIRED);

			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.EXPIRED, UNKNOWN_RESULT_MESSAGE]);
			expect(server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
		});

		it('sends an expired upload again as a new upload on retry', async () => {
			const { server, uploader, statuses, settled } = setup();
			let gone = false;
			server.intercept = (request) => {
				if (request.method === 'PATCH' && !gone) {
					gone = true;
					return { status: 503 };
				}
				return request.method === 'HEAD' && request.url.includes('upload-1') ? { status: 410 } : null;
			};
			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.EXPIRED);
			statuses.length = 0;

			expect(uploader.retry(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(server.uploads.get(`${ENDPOINT}upload-2/`).text).toBe(CONTENT);
		});
	});

	describe('offset check failures', () => {
		it('keeps the same upload when the offset check hits a server error', async () => {
			const { server, uploader, settled, storedText } = setup();
			let failures = 0;
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10' && failures === 0) {
					failures = 1;
					return { status: 503 };
				}
				if (request.method === 'HEAD' && failures === 1) {
					failures = 2;
					return { status: 502 };
				}
				return null;
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(failures).toBe(2);
			expect(server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
			expect(storedText()).toEqual([CONTENT]);
		});
	});

	describe('telling the page about a partly stored file', () => {
		const url = `${ENDPOINT}upload-9/`;

		function partlyStored(offset = 10) {
			const found = [];
			const context = setup({
				lookup: { uploads: [{ url, size: 26, offset }] },
				callbacks: {
					onResumeFound: (...args) => found.push(args),
					onStatusChange: (id, status) => context.statuses.push([id, status]),
					onProgress: (id, name, sentBytes, totalBytes) => context.progress.push([sentBytes, totalBytes]),
				},
			});
			context.server.uploads.set(url, { length: 26, text: CONTENT.slice(0, offset) });
			return { ...context, found };
		}

		it('waits for the page to confirm before it sends the rest', async () => {
			const { server, uploader, found, progress, settled, patches, storedText } = partlyStored();

			uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(found).toEqual([[0, 'clip.mp4', 10, 26]]));
			await new Promise((resolve) => setTimeout(resolve, 5));

			expect(server.requests).toEqual([]);
			expect(progress).toEqual([[10, 26]]);

			uploader.confirmResume(0);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(patches().map((request) => request.headers['Upload-Offset'])).toEqual(['10', '20']);
			expect(storedText()).toEqual([CONTENT]);
		});

		it('deletes the stored part and sends nothing when cancelled before the page confirms', async () => {
			const { server, uploader, found } = partlyStored();

			uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(found).toHaveLength(1));
			uploader.cancel(0);
			uploader.confirmResume(0);
			await vi.waitFor(() => expect(server.uploads.has(url)).toBe(false));

			expect(server.requests.map((request) => request.method)).toEqual(['DELETE']);
			expect(server.requests[0].headers['X-CSRFToken']).toBe('token-1');
		});

		it('deletes the stored part of every waiting file when all uploads are cancelled', async () => {
			const { server, uploader, found } = partlyStored();

			uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(found).toHaveLength(1));
			uploader.cancelAll();

			await vi.waitFor(() => expect(server.uploads.has(url)).toBe(false));
		});

		it('keeps the stored part when the upload is paused before the page confirms', async () => {
			const { server, uploader, found } = partlyStored();

			uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(found).toHaveLength(1));
			uploader.pauseUpload(0);
			await new Promise((resolve) => setTimeout(resolve, 5));

			expect(server.requests).toEqual([]);
			expect(server.uploads.get(url).text).toBe(CONTENT.slice(0, 10));
		});

		it('does not wait when the server holds the whole file', async () => {
			const { uploader, found, settled } = partlyStored(26);

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(found).toEqual([]);
		});

		it('does not wait for a new file', async () => {
			const found = [];
			const context = setup({
				callbacks: {
					onResumeFound: (...args) => found.push(args),
					onStatusChange: (id, status) => context.statuses.push([id, status]),
				},
			});

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(found).toEqual([]);
		});
	});

	describe('a file the browser can no longer read', () => {
		const FILE_NEEDED_MESSAGE = 'The browser can no longer read this file. Select it again to continue the upload.';

		function waitForSignInAfterFirstChunk(context) {
			let signedIn = true;
			context.server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') signedIn = false;
				return signedIn ? null : { status: 401 };
			};
			const file = makeFile();
			context.uploader.addFiles([file]);
			return {
				file,
				signIn: () => {
					context.server.intercept = () => null;
				},
			};
		}

		it('asks for the file again when it cannot be read after a sign-in, and keeps the stored part', async () => {
			const context = setup();
			const { file, signIn } = waitForSignInAfterFirstChunk(context);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			const requestsBefore = context.server.requests.length;

			loseAccess(file);
			signIn();
			context.statuses.length = 0;
			expect(context.uploader.continueUpload(0)).toBe(true);
			await context.settled(UPLOAD_STATUS.FILE_NEEDED);

			expect(context.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.FILE_NEEDED, FILE_NEEDED_MESSAGE]);
			// The server asked for more bytes, and the chunk that could not be read stored nothing.
			expect(context.server.requests.slice(requestsBefore).map((request) => request.method)).toEqual([
				'HEAD',
				'PATCH',
			]);
			expect(context.storedText()).toEqual([CONTENT.slice(0, 10)]);
			expect(context.events.filter(([name]) => name === 'error')).toEqual([]);
		});

		async function waitForFileAfterSignIn() {
			const context = setup();
			const { file, signIn } = waitForSignInAfterFirstChunk(context);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);
			signIn();
			context.uploader.continueUpload(0);
			await context.settled(UPLOAD_STATUS.FILE_NEEDED);
			context.statuses.length = 0;
			return context;
		}

		it('continues the same upload from the stored part when the same file is selected again', async () => {
			const context = await waitForFileAfterSignIn();

			expect(context.uploader.selectFileAgain(0, makeFile())).toBe(true);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.storedText()).toEqual([CONTENT]);
			expect(context.server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
			// Refused for the sign-in, then unreadable after Continue, then sent from the file selected again.
			expect(context.patches().map((request) => request.headers['Upload-Offset'])).toEqual([
				'0',
				'10',
				'10',
				'10',
				'20',
			]);
			expect(context.events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
		});

		it('refuses another file with the same name and size, so its bytes never join the stored part', async () => {
			const context = await waitForFileAfterSignIn();
			const requestsBefore = context.server.requests.length;

			expect(context.uploader.selectFileAgain(0, makeFile(CONTENT.toUpperCase()))).toBe(true);
			await vi.waitFor(() => expect(context.statuses.at(-1)?.[1]).toBe(UPLOAD_STATUS.FILE_NEEDED));

			expect(context.statuses.at(-1)).toEqual([
				0,
				UPLOAD_STATUS.FILE_NEEDED,
				'This is not the file the upload started with. Select clip.mp4 again to continue the upload.',
			]);
			expect(context.server.requests).toHaveLength(requestsBefore);
			expect(context.storedText()).toEqual([CONTENT.slice(0, 10)]);
		});

		it('asks for the file again when it becomes unreadable during the transfer', async () => {
			const { server, uploader, statuses, events, settled, storedText } = setup();
			const file = makeFile();
			server.intercept = (request) => {
				// The chunk at 10 is already read; the next one is not.
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') loseAccess(file);
				return null;
			};

			uploader.addFiles([file]);
			await settled(UPLOAD_STATUS.FILE_NEEDED);

			expect(statuses.at(-1)).toEqual([0, UPLOAD_STATUS.FILE_NEEDED, FILE_NEEDED_MESSAGE]);
			expect(statuses.map(([, status]) => status)).not.toContain(UPLOAD_STATUS.FAILED);
			expect(events.filter(([name]) => name === 'error')).toEqual([]);
			expect(storedText()).toEqual([CONTENT.slice(0, 20)]);
		});

		it('shows the bytes the server holds when the file becomes unreadable during a chunk', async () => {
			const { server, uploader, progress, settled } = setup({ retryDelays: [] });
			const file = makeFile();
			server.intercept = (request) => {
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '10') return null;
				loseAccess(file);
				return { networkError: true };
			};

			uploader.addFiles([file]);
			await settled(UPLOAD_STATUS.FILE_NEEDED);

			// The chunk left the browser in full, and none of it was stored.
			expect(progress).toContainEqual([20, 26]);
			expect(progress.at(-1)).toEqual([10, 26]);
		});

		it('refuses a file selected again when the upload has no fingerprint to check it against', async () => {
			vi.stubGlobal('crypto', {});
			try {
				const context = await waitForFileAfterSignIn();
				const requestsBefore = context.server.requests.length;

				expect(context.uploader.selectFileAgain(0, makeFile())).toBe(true);
				await vi.waitFor(() => expect(context.statuses.at(-1)?.[1]).not.toBe(UPLOAD_STATUS.UPLOADING));

				expect(context.statuses.at(-1)).toEqual([
					0,
					UPLOAD_STATUS.FILE_NEEDED,
					'This browser cannot check that the selected file is clip.mp4. Cancel this upload, then upload the file again.',
				]);
				expect(context.server.requests).toHaveLength(requestsBefore);
				expect(context.storedText()).toEqual([CONTENT.slice(0, 10)]);
			} finally {
				vi.unstubAllGlobals();
			}
		});

		it('ignores the file check of a transfer that was paused and continued while the check ran', async () => {
			const { server, uploader, statuses, events, settled, storedText } = setup({ retryDelays: [] });
			const file = makeFile();
			const slice = file.slice.bind(file);
			let releaseCheck = null;
			file.slice = (start, end) => {
				if (start !== 0 || end !== 1 || releaseCheck) return slice(start, end);
				const check = new Promise((resolve) => {
					releaseCheck = () => resolve(new ArrayBuffer(1));
				});
				return { size: 1, arrayBuffer: () => check };
			};
			let lostOnce = false;
			server.intercept = (request) => {
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '10') return null;
				if (!lostOnce) {
					lostOnce = true;
					return { networkError: true };
				}
				// The first transfer's check finishes while the continued transfer sends this chunk.
				releaseCheck();
				return null;
			};

			uploader.addFiles([file]);
			await vi.waitFor(() => expect(releaseCheck).not.toBeNull());
			expect(uploader.pauseUpload(0)).toBe(true);
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(statuses.map(([, status]) => status)).not.toContain(UPLOAD_STATUS.FAILED);
			expect(events.filter(([name]) => name === 'error')).toEqual([]);
			expect(storedText()).toEqual([CONTENT]);
		});

		it('finishes an upload the server holds in full without asking for the file again', async () => {
			const { server, uploader, statuses, events, settled, patches } = setup();
			const file = makeFile();
			let signedIn = true;
			server.intercept = (request) => {
				if (!signedIn) return { status: 401 };
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '20') return null;
				// The last chunk is stored, its response is lost, and the session ends before the retry.
				server.uploads.get(new URL(request.url, 'http://localhost').pathname).text += CONTENT.slice(20);
				signedIn = false;
				return { networkError: true };
			};

			uploader.addFiles([file]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);
			server.intercept = () => null;
			expect(uploader.continueUpload(0)).toBe(true);
			await vi.waitFor(() => expect(statuses.at(-1)?.[1]).not.toBe(UPLOAD_STATUS.UPLOADING));

			expect(statuses.at(-1)[1]).toBe(UPLOAD_STATUS.COMPLETE);
			expect(events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
			expect(patches()).toHaveLength(3);
		});

		const STOPPED = [UPLOAD_STATUS.COMPLETE, UPLOAD_STATUS.FILE_NEEDED, UPLOAD_STATUS.FAILED];

		// The last chunk is stored, its response is lost, and the file is moved at the same moment.
		function loseFileWithLastResponse({ server }, file, then = () => null) {
			server.intercept = (request) => {
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '20') return null;
				server.uploads.get(new URL(request.url, 'http://localhost').pathname).text += CONTENT.slice(20);
				loseAccess(file);
				server.intercept = then;
				return { networkError: true };
			};
		}

		it('finishes an upload whose last response was lost when its file is lost at the same time', async () => {
			const context = setup({ retryDelays: [] });
			const file = makeFile();
			loseFileWithLastResponse(context, file);

			context.uploader.addFiles([file]);
			await vi.waitFor(() => expect(STOPPED).toContain(context.statuses.at(-1)?.[1]));

			expect(context.statuses.at(-1)[1]).toBe(UPLOAD_STATUS.COMPLETE);
			expect(context.events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
			expect(context.patches()).toHaveLength(3);
		});

		it('fails when the server cannot be reached after the file is lost, and Retry finishes without the file', async () => {
			const context = setup({ retryDelays: [] });
			const file = makeFile();
			let reachable = false;
			loseFileWithLastResponse(context, file, () => (reachable ? null : { networkError: true }));

			context.uploader.addFiles([file]);
			await vi.waitFor(() => expect(STOPPED).toContain(context.statuses.at(-1)?.[1]));

			expect(context.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.FAILED, 'Upload failed.']);

			reachable = true;
			expect(context.uploader.retry(0)).toBe(true);
			await context.settled(UPLOAD_STATUS.COMPLETE);
			expect(context.patches()).toHaveLength(3);
		});

		it('waits for a sign-in, not for the file, when Continue finds the session still ended', async () => {
			const context = setup();
			const { file } = waitForSignInAfterFirstChunk(context);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);

			context.statuses.length = 0;
			expect(context.uploader.continueUpload(0)).toBe(true);
			await vi.waitFor(() => expect(context.statuses.at(-1)?.[1]).not.toBe(UPLOAD_STATUS.UPLOADING));

			expect(context.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.AWAITING_SIGN_IN, SIGN_IN_MESSAGE]);
		});

		it('shows an upload that expired during the wait as expired, not as needing its file', async () => {
			const context = setup();
			const { file } = waitForSignInAfterFirstChunk(context);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);
			context.server.intercept = (request) => (request.method === 'HEAD' ? { status: 410 } : null);

			context.statuses.length = 0;
			expect(context.uploader.continueUpload(0)).toBe(true);
			await vi.waitFor(() => expect(context.statuses.at(-1)?.[1]).not.toBe(UPLOAD_STATUS.UPLOADING));

			expect(context.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.EXPIRED, EXPIRED_MESSAGE]);
		});

		it('sends nothing more when the upload is cancelled while Continue checks the file', async () => {
			const context = setup();
			const { file, signIn } = waitForSignInAfterFirstChunk(context);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			signIn();
			const slice = file.slice.bind(file);
			let failRead = null;
			file.slice = (start, end) => {
				if (start !== 0 || end !== 1) return slice(start, end);
				const read = new Promise((resolve, reject) => {
					failRead = () => reject(new DOMException('The file is gone.', 'NotFoundError'));
				});
				return { size: 1, arrayBuffer: () => read };
			};

			context.uploader.continueUpload(0);
			await vi.waitFor(() => expect(failRead).not.toBeNull());
			const requestsBefore = context.server.requests.length;
			context.uploader.cancel(0);
			failRead();
			await new Promise((resolve) => setTimeout(resolve, 20));

			expect(context.server.requests.slice(requestsBefore).map((request) => request.method)).toEqual(['DELETE']);
		});

		it('deletes the stored part when cancelled while the file selected again is read', async () => {
			const context = await waitForFileAfterSignIn();
			const again = makeFile();
			const slice = again.slice.bind(again);
			let reading = false;
			again.slice = (start, end) => {
				if (start !== 0 || end !== 1) return slice(start, end);
				reading = true;
				return { size: 1, arrayBuffer: () => new Promise(() => {}) };
			};

			expect(context.uploader.selectFileAgain(0, again)).toBe(true);
			await vi.waitFor(() => expect(reading).toBe(true));
			context.uploader.cancel(0);

			await vi.waitFor(() => expect(context.server.requests.at(-1)?.method).toBe('DELETE'));
			expect(context.storedText()).toEqual([]);
		});

		it('keeps the name the upload started with when a renamed copy is selected again', async () => {
			const context = setup();
			context.fetchImpl.mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });
			const file = makeFile();
			context.uploader.addFiles([file]);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);
			context.statuses.length = 0;
			context.uploader.continueUpload(0);
			await context.settled(UPLOAD_STATUS.FILE_NEEDED);
			// Nothing to finish on the server, and nothing to send: no upload is created.
			expect(context.server.requests).toEqual([]);

			expect(context.uploader.selectFileAgain(0, makeFile(CONTENT, 'renamed.mp4'))).toBe(true);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			const names = context.fetchImpl.mock.calls.map(([url]) =>
				new URL(url, 'http://localhost').searchParams.get('filename')
			);
			expect(names).toEqual(['clip.mp4', 'clip.mp4', 'clip.mp4']);
			const create = context.server.requests.find((request) => request.method === 'POST');
			expect(create.headers['Upload-Metadata']).toContain(`filename ${btoa('clip.mp4')}`);
		});
	});

	describe('progress of an upload that stops', () => {
		it('shows the bytes the server holds when the last chunk is refused for a sign-in', async () => {
			const { server, uploader, progress, settled, storedText } = setup();
			let signedIn = false;
			server.intercept = (request) =>
				!signedIn && request.method === 'PATCH' && request.headers['Upload-Offset'] === '20'
					? { status: 401 }
					: null;

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			// The refused chunk left the browser in full, and none of it was stored.
			expect(progress).toContainEqual([26, 26]);
			expect(progress.at(-1)).toEqual([20, 26]);

			signedIn = true;
			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);
			expect(storedText()).toEqual([CONTENT]);
			expect(progress.at(-1)).toEqual([26, 26]);
		});

		// A server that reads the body as it arrives keeps the part of an interrupted chunk it read.
		it('asks the server what it holds when the upload is paused during a chunk', async () => {
			const { server, uploader, progress, settled, storedText } = setup();
			server.intercept = (request) => {
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '10') return null;
				server.uploads.get(new URL(request.url, 'http://localhost').pathname).text += CONTENT.slice(10, 14);
				uploader.pauseUpload(0);
				return { networkError: true };
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.PAUSED);
			await vi.waitFor(() => expect(progress.at(-1)).toEqual([14, 26]));

			// After the chunk left the browser, the bar never drops to the 10 bytes of the last answered
			// chunk, which is less than the server holds.
			const sentInFull = progress.findLastIndex(([sent]) => sent === 20);
			expect(progress.slice(sentInFull)).toEqual([
				[20, 26],
				[14, 26],
			]);
			const check = server.requests.at(-1);
			expect(check.method).toBe('HEAD');
			expect(check.headers).toMatchObject({ 'Tus-Resumable': '1.0.0', 'X-CSRFToken': 'token-1' });

			server.intercept = () => null;
			uploader.continueUpload(0);
			await settled(UPLOAD_STATUS.COMPLETE);
			expect(storedText()).toEqual([CONTENT]);
		});

		it('shows the last offset the server reported when it cannot be asked after a pause', async () => {
			const { server, uploader, progress, settled } = setup();
			server.intercept = (request) => {
				if (request.method === 'HEAD') return { status: 503 };
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '10') return null;
				uploader.pauseUpload(0);
				return { networkError: true };
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.PAUSED);

			await vi.waitFor(() => expect(progress.at(-1)).toEqual([10, 26]));
		});

		it('shows the bytes the server holds when the upload fails', async () => {
			const { server, uploader, progress, settled } = setup();
			server.intercept = (request) =>
				request.method === 'PATCH' && request.headers['Upload-Offset'] === '10' ? { status: 503 } : null;

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.FAILED);

			expect(progress.at(-1)).toEqual([10, 26]);
		});

		it('shows nothing stored when the first chunk of a new upload is refused', async () => {
			const { server, uploader, progress, settled } = setup();
			server.intercept = (request) => (request.method === 'PATCH' ? { status: 401 } : null);

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			expect(progress).toContainEqual([10, 26]);
			expect(progress.at(-1)).toEqual([0, 26]);
		});

		it('shows the offset of a resumed upload whose first chunk is refused', async () => {
			const url = `${ENDPOINT}upload-9/`;
			const { server, uploader, progress, settled } = setup({
				lookup: { uploads: [{ url, size: 26, offset: 10 }] },
			});
			server.uploads.set(url, { length: 26, text: CONTENT.slice(0, 10) });
			server.intercept = (request) => (request.method === 'PATCH' ? { status: 401 } : null);

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			expect(progress.at(-1)).toEqual([10, 26]);
		});
	});

	describe('lookup that needs a sign-in', () => {
		it('waits for sign-in and repeats the lookup, so the unfinished upload is continued', async () => {
			const context = setup();
			context.server.uploads.set(`${ENDPOINT}upload-9/`, { length: 26, text: CONTENT.slice(0, 10) });
			context.fetchImpl.mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			expect(context.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.AWAITING_SIGN_IN, SIGN_IN_MESSAGE]);
			expect(context.server.requests).toEqual([]);

			context.fetchImpl.mockResolvedValue({
				ok: true,
				status: 200,
				json: async () => ({ uploads: [{ url: `${ENDPOINT}upload-9/`, size: 26, offset: 10 }] }),
			});
			context.statuses.length = 0;
			expect(context.uploader.continueUpload(0)).toBe(true);
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.server.requests.map((request) => request.method)).toEqual(['HEAD', 'PATCH', 'PATCH']);
			expect(context.storedText()).toEqual([CONTENT]);
		});

		it('waits for the page account when the lookup finds another account signed in', async () => {
			const context = setup({ account: 'owner' });
			context.fetchImpl.mockResolvedValueOnce({
				ok: false,
				status: 401,
				headers: new Headers({ 'X-Upload-Sign-In': 'other-account' }),
				json: async () => ({}),
			});

			context.uploader.addFiles([makeFile()]);
			await context.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);

			expect(context.statuses.at(-1)).toEqual([
				0,
				UPLOAD_STATUS.AWAITING_SIGN_IN,
				'You are signed in to another account. Sign in again as owner in another tab, then continue this upload.',
			]);
			expect(context.server.requests).toEqual([]);
		});
	});

	describe('a final response that never arrived', () => {
		// The server completed the upload, so it no longer lists it as unfinished.
		async function uploadWithLostFinalResponse() {
			const first = setup();
			first.server.intercept = (request) => {
				// The page is gone before any retry reaches the server.
				if (request.method === 'HEAD') return { networkError: true };
				if (request.method !== 'PATCH' || request.headers['Upload-Offset'] !== '20') return null;
				return request.body.text().then((text) => {
					first.server.uploads.get(new URL(request.url, 'http://localhost').pathname).text += text;
					return { networkError: true };
				});
			};
			first.uploader.addFiles([makeFile()]);
			await first.settled(UPLOAD_STATUS.FAILED);
			expect(first.storedText()).toEqual([CONTENT]);
			return first;
		}

		function reloadedPage(first) {
			first.server.intercept = () => null;
			first.server.requests.length = 0;
			const storage = memoryStorage();
			first.storage.entries.forEach((value, key) => storage.setItem(key, value));
			return setup({ server: first.server, storage });
		}

		it('recovers the media after a reload without sending or creating anything again', async () => {
			const first = await uploadWithLostFinalResponse();
			const second = reloadedPage(first);

			second.uploader.addFiles([makeFile()]);
			await second.settled(UPLOAD_STATUS.COMPLETE);

			expect(second.server.requests.map((request) => request.method)).toEqual(['HEAD']);
			expect(second.events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
			expect(second.server.uploads.size).toBe(1);
		});

		it('finishes the remembered upload when Continue repeats the lookup for a file that cannot be read', async () => {
			const first = await uploadWithLostFinalResponse();
			const second = reloadedPage(first);
			second.fetchImpl.mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({}) });
			const file = makeFile();
			second.uploader.addFiles([file]);
			await second.settled(UPLOAD_STATUS.AWAITING_SIGN_IN);
			loseAccess(file);

			second.statuses.length = 0;
			expect(second.uploader.continueUpload(0)).toBe(true);
			await vi.waitFor(() => expect(second.statuses.at(-1)?.[1]).not.toBe(UPLOAD_STATUS.UPLOADING));

			expect(second.statuses.at(-1)[1]).toBe(UPLOAD_STATUS.COMPLETE);
			expect(second.server.requests.map((request) => request.method)).toEqual(['HEAD']);
			expect(second.events.at(-1)).toEqual(['complete', 0, { media_url: MEDIA_URL }]);
		});

		it('uploads a renamed copy as a new file instead of taking the first upload', async () => {
			const first = await uploadWithLostFinalResponse();
			const second = reloadedPage(first);

			second.uploader.addFiles([makeFile(CONTENT, 'renamed.mp4')]);
			await second.settled(UPLOAD_STATUS.COMPLETE);

			expect(second.server.requests[0].method).toBe('POST');
			expect(second.storedText()).toEqual([CONTENT, CONTENT]);
		});

		it('remembers the upload under a key that does not show the file name', async () => {
			const first = await uploadWithLostFinalResponse();

			const [[key, value]] = [...first.storage.entries];
			expect(key).toMatch(/^cinemata-upload:[0-9a-f]{64}$/);
			expect(`${key}${value}`).not.toContain('clip');
		});

		it('does not recall an upload another account remembered on this browser', async () => {
			const first = await uploadWithLostFinalResponse();
			first.server.intercept = () => null;
			first.server.requests.length = 0;
			const second = setup({ server: first.server, storage: first.storage, account: 'someone-else' });

			second.uploader.addFiles([makeFile()]);
			await second.settled(UPLOAD_STATUS.COMPLETE);

			expect(second.server.requests[0].method).toBe('POST');
			expect(second.statuses.map((entry) => entry[1])).not.toContain(UPLOAD_STATUS.EXPIRED);
		});

		it('forgets remembered uploads the server no longer keeps when the engine starts', async () => {
			const storage = memoryStorage();
			const fresh = JSON.stringify({ url: '/fu/tus/a/', at: Date.now() });
			storage.setItem('cinemata-upload:fresh', fresh);
			storage.setItem(
				'cinemata-upload:old',
				JSON.stringify({ url: '/fu/tus/b/', at: Date.now() - REMEMBER_UPLOAD_MS })
			);
			storage.setItem('cinemata-upload:/fu/tus/:final:abc:clip.mp4', '/fu/tus/c/'); // the earlier format
			storage.setItem('unrelated', 'kept');

			setup({ storage });

			expect([...storage.entries.keys()].sort()).toEqual(['cinemata-upload:fresh', 'unrelated']);
		});

		it('uploads the same file again once its completion was seen', async () => {
			const { server, uploader, settled, storage } = setup();
			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);
			expect(storage.entries.size).toBe(0);

			const second = setup({ server, storage });
			second.uploader.addFiles([makeFile()]);
			await second.settled(UPLOAD_STATUS.COMPLETE);

			expect(server.uploads.size).toBe(2);
		});

		it('waits for the user when the remembered upload is gone, then sends the file on retry', async () => {
			const first = await uploadWithLostFinalResponse();
			// The server removed the completed upload; its media may exist.
			first.server.uploads.clear();
			const second = reloadedPage(first);

			second.uploader.addFiles([makeFile()]);
			await second.settled(UPLOAD_STATUS.EXPIRED);

			expect(second.statuses.at(-1)).toEqual([0, UPLOAD_STATUS.EXPIRED, UNKNOWN_RESULT_MESSAGE]);
			expect(second.server.requests.map((request) => request.method)).toEqual(['HEAD']);
			expect(second.storage.entries.size).toBe(0);

			expect(second.uploader.retry(0)).toBe(true);
			await second.settled(UPLOAD_STATUS.COMPLETE);
			expect(second.server.requests.map((request) => request.method).slice(0, 2)).toEqual(['HEAD', 'POST']);
			expect(second.storedText()).toEqual([CONTENT]);
		});
	});

	describe('pause, continue and cancel', () => {
		it('starts one transfer when paused and continued while the lookup is pending', async () => {
			const context = setup();
			const lookups = [];
			context.fetchImpl.mockImplementation(
				() =>
					new Promise((resolve) =>
						lookups.push(() => resolve({ ok: true, status: 200, json: async () => ({ uploads: [] }) }))
					)
			);

			context.uploader.addFiles([makeFile()]);
			await vi.waitFor(() => expect(lookups).toHaveLength(1));
			context.uploader.pauseUpload(0);
			context.uploader.continueUpload(0);
			await vi.waitFor(() => expect(lookups).toHaveLength(2));
			lookups.forEach((answer) => answer());
			await context.settled(UPLOAD_STATUS.COMPLETE);

			expect(context.server.requests.filter((request) => request.method === 'POST')).toHaveLength(1);
			expect(context.storedText()).toEqual([CONTENT]);
		});

		it('pauses between chunks and continues from the server offset', async () => {
			const { server, uploader, statuses, settled, patches, storedText } = setup();
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') uploader.pauseUpload(0);
				return null;
			};

			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.PAUSED);
			await new Promise((resolve) => setTimeout(resolve, 5));
			const sentWhilePaused = patches().length;
			server.intercept = () => null;
			statuses.length = 0;

			expect(uploader.continueUpload(0)).toBe(true);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(sentWhilePaused).toBe(2);
			expect(storedText()).toEqual([CONTENT]);
		});

		it('deletes the unfinished upload on the server when cancelled', async () => {
			const { server, uploader, events, settled } = setup();
			server.intercept = (request) => {
				if (request.method === 'PATCH' && request.headers['Upload-Offset'] === '10') uploader.pauseUpload(0);
				return null;
			};
			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.PAUSED);

			uploader.cancel(0);

			await vi.waitFor(() => expect(server.requests.at(-1).method).toBe('DELETE'));
			expect(server.requests.at(-1).headers['X-CSRFToken']).toBe('token-1');
			expect(events.at(-1)).toEqual(['cancel', 0]);
			expect(uploader.getFile(0)).toBeUndefined();
		});

		it('keeps a completed upload on the server when reset', async () => {
			const { server, uploader, settled } = setup();
			uploader.addFiles([makeFile()]);
			await settled(UPLOAD_STATUS.COMPLETE);

			uploader.reset();
			await new Promise((resolve) => setTimeout(resolve, 5));

			expect(server.requests.some((request) => request.method === 'DELETE')).toBe(false);
		});
	});

	describe('validation', () => {
		const cases = [
			['a file type that is not allowed', makeFile(CONTENT, 'notes.txt'), /invalid extension.*mp4, mov/],
			['an empty file', makeFile(''), /is empty/],
			['a file over the size limit', makeFile(CONTENT.repeat(2)), /too large/],
		];

		it.each(cases)('refuses %s without contacting the server', async (_name, file, message) => {
			const { server, uploader, events, fetchImpl } = setup({
				validation: { allowedExtensions: ['mp4', 'mov'], sizeLimit: 30 },
			});

			uploader.addFiles([file]);

			expect(events).toEqual([['error', null, expect.stringMatching(message)]]);
			expect(server.requests).toEqual([]);
			expect(fetchImpl).not.toHaveBeenCalled();
		});

		it('refuses files past the item limit with the caller’s message', async () => {
			const { uploader, events, settled } = setup({
				validation: { itemLimit: 1 },
				messages: { tooManyItems: (count, limit) => `${count} files, limit ${limit}` },
			});

			uploader.addFiles([makeFile(), makeFile(CONTENT, 'second.mp4')]);
			await settled(UPLOAD_STATUS.COMPLETE);

			expect(events).toContainEqual(['error', null, '2 files, limit 1']);
			expect(events.filter(([name]) => name === 'submitted')).toEqual([['submitted', 0, 'clip.mp4']]);
		});
	});
});
