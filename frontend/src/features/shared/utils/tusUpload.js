// Shared upload engine for the single, bulk and file-replacement flows, built on tus-js-client.
//
// The server's offset is the authority: every start, retry and resume asks the server how many
// bytes it holds (HEAD) and continues from there. Before a file is sent, the server is asked for
// the caller's unfinished upload of the same file (name, size and a content fingerprint), so
// selecting the file again after a reload, or after signing in again, continues that upload.
// A page that passes onResumeFound is told first, and the upload waits for confirmResume.
// The browser also remembers the URL of an upload until it sees that upload end, which recovers
// the media of an upload whose final response was lost.

// The package's default entry is its Node build, which cannot read a browser File.
import { DefaultHttpStack, DetailedError, Upload } from 'tus-js-client/lib.esm/browser/index.js';
import { formatBytes } from './formatBytes';
import { UPLOAD_ID_HEADER } from './uploadId';

// nginx hands a request to the application only once its body is complete, so an interrupted
// request stores nothing. The chunk size bounds how much one interruption can cost.
export const UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024;

// Waits between automatic retries. tus-js-client starts the list again whenever a retry makes progress.
export const RETRY_DELAYS_MS = Object.freeze([1000, 2000, 4000, 8000, 16000, 30000]);

export const UPLOAD_STATUS = Object.freeze({
	UPLOADING: 'uploading',
	PAUSED: 'paused',
	AWAITING_SIGN_IN: 'awaiting-sign-in',
	// The browser can no longer read the file; selectFileAgain continues the same upload.
	FILE_NEEDED: 'file-needed',
	EXPIRED: 'expired',
	FAILED: 'failed',
	COMPLETE: 'complete',
});

export const SIGN_IN_MESSAGE = 'Your session ended. Sign in again in another tab, then continue this upload.';
export const FILE_NEEDED_MESSAGE = 'The browser can no longer read this file. Select it again to continue the upload.';
export const EXPIRED_MESSAGE = 'This upload expired. Retry to send the file again.';
export const UNKNOWN_RESULT_MESSAGE =
	'This file may already be uploaded. Check your media, then retry only if it is missing.';

const MEDIA_URL_HEADER = 'X-Media-Url';
// The page's account, percent-encoded. A request from another signed-in account gets 401, not 404,
// with SIGN_IN_HEADER set to SIGN_IN_OTHER_ACCOUNT.
const ACCOUNT_HEADER = 'X-Upload-Account';
const SIGN_IN_HEADER = 'X-Upload-Sign-In';
const SIGN_IN_OTHER_ACCOUNT = 'other-account';
// Set by the server on the 410 of an upload whose completion failed after it may have saved a media.
const RESULT_HEADER = 'X-Upload-Result';
const RESULT_UNKNOWN = 'unknown';
const PENDING_UPLOAD_PREFIX = 'cinemata-upload:';
// As long as the server keeps an untouched upload (ORPHANED_UPLOAD_CLEANUP_HOURS, 24 by default).
export const REMEMBER_UPLOAD_MS = 24 * 60 * 60 * 1000;
const FINGERPRINT_SAMPLE_BYTES = 1024 * 1024;

class SignInRequired extends Error {
	/** `otherAccount`: an account other than the page's is signed in. */
	constructor(otherAccount = false) {
		super('Sign-in required.');
		this.otherAccount = otherAccount;
	}
}
class UploadGone extends Error {
	/** `resultUnknown`: the upload ended on the server and its media may already exist. */
	constructor(resultUnknown = false) {
		super('The upload is gone.');
		this.resultUnknown = resultUnknown;
	}
}

function toHex(buffer) {
	return Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** SHA-256 of the file's size, modification time, first and last MiB; null when Web Crypto is unavailable. */
export async function fileFingerprint(file) {
	const subtle = globalThis.crypto?.subtle;
	if (!subtle || typeof file?.slice !== 'function') return null;
	const head = file.slice(0, FINGERPRINT_SAMPLE_BYTES);
	const tail = file.slice(Math.max(FINGERPRINT_SAMPLE_BYTES, file.size - FINGERPRINT_SAMPLE_BYTES));
	const prefix = new TextEncoder().encode(`${file.size}:${file.lastModified || 0}:`);
	const parts = [prefix, new Uint8Array(await head.arrayBuffer()), new Uint8Array(await tail.arrayBuffer())];
	const bytes = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
	let offset = 0;
	for (const part of parts) {
		bytes.set(part, offset);
		offset += part.length;
	}
	return toHex(await subtle.digest('SHA-256', bytes));
}

// A file moved or deleted on disk keeps its File object; only reading it shows the loss.
async function isReadable(file) {
	try {
		await file.slice(0, 1).arrayBuffer();
		return true;
	} catch {
		return false;
	}
}

function browserStorage() {
	try {
		return globalThis.localStorage ?? null;
	} catch {
		return null;
	}
}

function pathOf(url) {
	try {
		return new URL(url, globalThis.location?.href ?? 'http://localhost').pathname;
	} catch {
		return url;
	}
}

function isSameFile(a, b) {
	return a === b || (a.name === b.name && a.size === b.size && a.lastModified === b.lastModified);
}

function newUploadId() {
	return globalThis.crypto?.randomUUID?.() ?? '';
}

const UPLOAD_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** The server's id of the upload at `url`, when it has the format nginx and the application log. */
function serverUploadId(url) {
	const id = url ? pathOf(url).replace(/\/+$/, '').split('/').pop() : '';
	return UPLOAD_ID_PATTERN.test(id) ? id : null;
}

function extensionOf(name) {
	const dot = name.lastIndexOf('.');
	return dot < 0 ? '' : name.slice(dot + 1).toLowerCase();
}

function serverMessage(error) {
	try {
		return JSON.parse(error?.originalResponse?.getBody() || '{}').error || '';
	} catch {
		return '';
	}
}

/**
 * Creates the upload engine for one page.
 *
 * `callbacks` (all optional): onSubmitted(id, name), onProgress(id, name, sentBytes, totalBytes),
 * onStatusChange(id, status, message), onComplete(id, name, { media_url }), onError(id, name, message),
 * onCancel(id) and onResumeFound(id, name, storedBytes, totalBytes). `onError` runs once an upload
 * has failed for good, and with a null id when a selected file is refused. `onResumeFound` runs when
 * the server already holds part of a selected file; the upload then waits for `confirmResume(id)`. `getHeaders` is read before every request, so a CSRF token issued by a
 * new sign-in is picked up.
 */
export function createTusUploader({
	endpoint,
	getHeaders = () => ({}),
	metadata = {},
	validation = {},
	messages = {},
	callbacks = {},
	chunkSize = UPLOAD_CHUNK_SIZE,
	retryDelays = RETRY_DELAYS_MS,
	fetchImpl = (...args) => globalThis.fetch(...args),
	storage = browserStorage(),
	// The page's account: the uploads this engine remembers, and the account it names in ACCOUNT_HEADER.
	// Another account on the same browser has its own entries.
	account = globalThis.MediaCMS?.user?.username ?? '',
	httpStack,
}) {
	const items = new Map();
	let nextId = 0;
	const accountHeaders = account ? { [ACCOUNT_HEADER]: encodeURIComponent(account) } : {};
	const requestHeaders = (item) => ({
		...getHeaders(),
		...accountHeaders,
		...(item?.uuid ? { [UPLOAD_ID_HEADER]: item.uuid } : {}),
	});
	const signInMessage = (cause) =>
		cause.otherAccount
			? `You are signed in to another account. Sign in again as ${account} in another tab, then continue this upload.`
			: SIGN_IN_MESSAGE;

	// The URL of an upload whose completion this browser has not seen. If the response to the
	// last byte is lost and the page reloads, the server no longer lists the upload as
	// unfinished; asking this URL returns the media it created, so the file is not sent, and
	// the media not created, a second time. The entry is dropped once the upload is seen to end.
	// The key names the same file the server lookup does, plus the account, so a renamed copy and
	// another account's copy are different uploads. It is a hash: the entry outlives the session,
	// and a file name must not stay readable on a shared machine.
	async function pendingKeyOf(item) {
		const subtle = globalThis.crypto?.subtle;
		if (!item.fingerprint || !subtle) return null;
		const mode = metadata.is_draft ? 'draft' : 'final';
		const identity = [endpoint, mode, account, item.fingerprint, item.name].join('\n');
		return PENDING_UPLOAD_PREFIX + toHex(await subtle.digest('SHA-256', new TextEncoder().encode(identity)));
	}

	// An entry older than the server keeps an upload points at nothing, so it is not used.
	function readPending(key) {
		try {
			const entry = JSON.parse(storage?.getItem(key));
			return entry?.url && Date.now() - entry.at < REMEMBER_UPLOAD_MS ? entry : null;
		} catch {
			return null;
		}
	}

	function pendingUrl(item) {
		return item.pendingKey ? (readPending(item.pendingKey)?.url ?? null) : null;
	}

	function setPendingUrl(item, url) {
		if (!item.pendingKey) return;
		try {
			if (url) storage?.setItem(item.pendingKey, JSON.stringify({ url, at: Date.now() }));
			else storage?.removeItem(item.pendingKey);
		} catch {
			// Without the entry a lost final response is not recovered; the upload itself is unaffected.
		}
	}

	// An upload nobody comes back to would leave its entry forever.
	function forgetStaleUploads() {
		try {
			const keys = [];
			for (let index = 0; index < (storage?.length ?? 0); index += 1) {
				const key = storage.key(index);
				if (key?.startsWith(PENDING_UPLOAD_PREFIX)) keys.push(key);
			}
			keys.filter((key) => !readPending(key)).forEach((key) => storage.removeItem(key));
		} catch {
			// Storage that cannot be listed keeps its entries; each one is still ignored once stale.
		}
	}
	forgetStaleUploads();

	const notify = (name, ...args) => callbacks[name]?.(...args);

	// While a chunk is on its way, tus-js-client reports the bytes that left the browser, and the
	// server may hold fewer. A stopped upload shows the server's offset instead. A refused chunk
	// stores nothing, so these statuses show the last offset the server reported. A paused upload
	// is different: see reportStoredBytesAfterPause.
	const STOPPED_STATUSES = [UPLOAD_STATUS.AWAITING_SIGN_IN, UPLOAD_STATUS.FILE_NEEDED, UPLOAD_STATUS.FAILED];

	function reportStoredBytes(item) {
		if (item.acceptedBytes != null) {
			notify('onProgress', item.id, item.name, item.acceptedBytes, item.file.size);
		}
	}

	function setStatus(item, status, message = '') {
		item.status = status;
		// Before the status, so a caller that derives a status from the progress ends on the real one.
		if (STOPPED_STATUSES.includes(status)) reportStoredBytes(item);
		notify('onStatusChange', item.id, status, message);
	}

	function fail(item, message) {
		setStatus(item, UPLOAD_STATUS.FAILED, message);
		notify('onError', item.id, item.name, message);
	}

	function refusal(file) {
		const { allowedExtensions = [], sizeLimit, itemLimit } = validation;
		if (itemLimit && items.size >= itemLimit) {
			return (
				messages.tooManyItems?.(items.size + 1, itemLimit) ??
				`Too many items (${items.size + 1}) would be uploaded. Item limit is ${itemLimit}.`
			);
		}
		if (allowedExtensions.length && !allowedExtensions.includes(extensionOf(file.name))) {
			return `${file.name} has an invalid extension. Valid extension(s): ${allowedExtensions.join(', ')}.`;
		}
		if (file.size === 0) return `${file.name} is empty, please select files again without it.`;
		if (sizeLimit && file.size > sizeLimit) {
			return `${file.name} is too large, maximum file size is ${formatBytes(sizeLimit)}.`;
		}
		return '';
	}

	/** The caller's unfinished upload of this file on the server: `{ url, offset }`, or null. */
	async function findUpload(item) {
		if (!item.fingerprint) return null;
		const query = new URLSearchParams({
			filename: item.name,
			total_size: String(item.file.size),
			fingerprint: item.fingerprint,
			// A draft (bulk) upload and a non-draft (single) upload of one file are different uploads.
			...(metadata.is_draft ? { is_draft: metadata.is_draft } : {}),
		});
		let response;
		try {
			response = await fetchImpl(`${endpoint}?${query}`, {
				credentials: 'same-origin',
				headers: { Accept: 'application/json', ...accountHeaders },
			});
		} catch {
			// Without an answer the file uploads from the start.
			return null;
		}
		// Starting a new upload now would abandon the bytes the server holds for this file.
		if (response.status === 401) {
			throw new SignInRequired(response.headers?.get?.(SIGN_IN_HEADER) === SIGN_IN_OTHER_ACCOUNT);
		}
		if (!response.ok) return null;
		try {
			const found = (await response.json())?.uploads?.[0];
			if (!found?.url) return null;
			return { url: new URL(found.url, globalThis.location?.href).toString(), offset: Number(found.offset) || 0 };
		} catch {
			return null;
		}
	}

	// Two rows of one engine must never drive one upload: they would trade 409 and 423 until the
	// last byte, cancelling one would delete the other's bytes, and both would end on one media.
	// A row that has no upload URL yet may be about to get this one, so the same file counts too.
	function drivenByAnotherItem(item, uploadUrl) {
		const path = pathOf(uploadUrl);
		for (const other of items.values()) {
			if (other === item || other.status === UPLOAD_STATUS.COMPLETE) continue;
			const otherUrl = other.upload?.url;
			if (otherUrl ? pathOf(otherUrl) === path : isSameFile(other.file, item.file)) return true;
		}
		return false;
	}

	// The id sent as X-Upload-Id. Once the upload exists it is the server's id, so the log lines of
	// one upload share one id across reloads and resumes. Only the creation request, which has no
	// server id yet, carries the id minted in the browser.
	function adoptUploadIdOf(item, uploadUrl) {
		item.uuid = serverUploadId(uploadUrl) ?? item.provisionalUuid;
	}

	function buildUpload(item, uploadUrl) {
		const upload = new Upload(item.file, {
			endpoint,
			uploadUrl,
			chunkSize,
			retryDelays: [...retryDelays],
			// The engine does its own lookup and bookkeeping (findUploadUrl, pendingUrl).
			storeFingerprintForResuming: false,
			metadata: {
				...metadata,
				filename: item.name,
				...(item.fingerprint ? { fingerprint: item.fingerprint } : {}),
			},
			...(httpStack ? { httpStack } : {}),
			onBeforeRequest(request) {
				Object.entries(requestHeaders(item)).forEach(([name, value]) => request.setHeader(name, value));
			},
			onAfterResponse(request, response) {
				const status = response.getStatus();
				const mediaUrl = response.getHeader(MEDIA_URL_HEADER);
				if (mediaUrl) item.mediaUrl = mediaUrl;
				if (status === 401) {
					throw new SignInRequired(response.getHeader(SIGN_IN_HEADER) === SIGN_IN_OTHER_ACCOUNT);
				}
				// A created upload holds nothing yet, and its response carries no offset.
				if (request.getMethod() === 'POST' && status < 400) item.acceptedBytes = 0;
				const offset = Number.parseInt(response.getHeader('Upload-Offset'), 10);
				if (status < 400 && !Number.isNaN(offset)) item.acceptedBytes = offset;
				// tus-js-client answers any failed HEAD except 423 by silently creating a new upload,
				// which would send the whole file again and could create a second media.
				if (request.getMethod() === 'HEAD' && status >= 400 && status !== 423) {
					if (status < 500) throw new UploadGone(response.getHeader(RESULT_HEADER) === RESULT_UNKNOWN);
					// Thrown, a server error goes through the retries and keeps the upload URL.
					throw new Error(`Offset check failed with status ${status}.`);
				}
			},
			onUploadUrlAvailable() {
				adoptUploadIdOf(item, item.upload?.url);
				setPendingUrl(item, item.upload?.url);
			},
			onShouldRetry(error) {
				if (error.causingError instanceof SignInRequired || error.causingError instanceof UploadGone) {
					return false;
				}
				// A chunk of a file the browser cannot read fails like a lost connection, at every attempt.
				if (item.fileLost && !error.originalResponse && error.originalRequest?.getMethod() === 'PATCH') {
					return false;
				}
				const status = error.originalResponse ? error.originalResponse.getStatus() : 0;
				const retryable = status < 400 || status >= 500 || status === 409 || status === 423;
				return retryable && globalThis.navigator?.onLine !== false;
			},
			onProgress(sentBytes, totalBytes) {
				notify('onProgress', item.id, item.name, sentBytes, totalBytes);
			},
			onSuccess() {
				setPendingUrl(item, null);
				setStatus(item, UPLOAD_STATUS.COMPLETE);
				notify('onComplete', item.id, item.name, { media_url: item.mediaUrl || '' });
			},
			onError(error) {
				const cause = error instanceof DetailedError ? error.causingError : null;
				if (cause instanceof SignInRequired) {
					setStatus(item, UPLOAD_STATUS.AWAITING_SIGN_IN, signInMessage(cause));
				} else if (cause instanceof UploadGone) {
					setPendingUrl(item, null);
					item.upload = null;
					item.acceptedBytes = null;
					// A remembered upload the server no longer has, or one whose completion failed,
					// may have created its media. Sending the file again is the user's decision, through Retry.
					const unknown = item.recalled || cause.resultUnknown;
					setStatus(item, UPLOAD_STATUS.EXPIRED, unknown ? UNKNOWN_RESULT_MESSAGE : EXPIRED_MESSAGE);
					item.recalled = false;
				} else if (error?.originalResponse) {
					fail(item, serverMessage(error) || 'Upload failed.');
				} else {
					// In a browser a lost file fails its requests like a lost connection.
					const failedWith = item.upload;
					// Pausing and continuing during the check starts another transfer of the same Upload.
					const failedStart = item.startToken;
					const failedMethod = error?.originalRequest?.getMethod?.();
					isReadable(item.file).then((readable) => {
						if (items.get(item.id) !== item || item.upload !== failedWith) return;
						if (item.startToken !== failedStart || item.status !== UPLOAD_STATUS.UPLOADING) return;
						const knownLost = item.fileLost;
						item.fileLost = !readable;
						// Without an answer from the server, Retry asks it again; it may need no more bytes.
						if (readable || failedMethod !== 'PATCH') fail(item, 'Upload failed.');
						// The server asked for more bytes after the file was found lost.
						else if (knownLost) setStatus(item, UPLOAD_STATUS.FILE_NEEDED, FILE_NEEDED_MESSAGE);
						// The server may hold the whole file, as when the last response was lost.
						else item.upload.start();
					});
				}
			},
		});
		// tus-js-client sets the URL only once start() resolves; until then abort(true) could not
		// delete the stored bytes.
		if (uploadUrl) upload.resumeFromPreviousUpload({ uploadUrl });
		return upload;
	}

	// How much of an interrupted chunk the server keeps depends on what sits in front of it: a
	// proxy that buffers the request stores nothing, and a server that reads the body as it arrives
	// keeps what it read. Only the server knows, so a paused upload asks it. Without an answer the
	// bar shows the last offset the server reported.
	async function reportStoredBytesAfterPause(item, aborted) {
		const upload = item.upload;
		const stale = () =>
			items.get(item.id) !== item || item.upload !== upload || item.status !== UPLOAD_STATUS.PAUSED;
		try {
			// The server stops writing the interrupted chunk once the request is gone.
			await aborted;
			if (upload?.url && !stale()) {
				const request = (httpStack ?? new DefaultHttpStack()).createRequest('HEAD', upload.url);
				const headers = { 'Tus-Resumable': '1.0.0', ...requestHeaders(item) };
				Object.entries(headers).forEach(([name, value]) => request.setHeader(name, value));
				const response = await request.send();
				const offset = Number.parseInt(response.getHeader('Upload-Offset'), 10);
				if (response.getStatus() < 400 && !Number.isNaN(offset) && !stale()) item.acceptedBytes = offset;
			}
		} catch {
			// Continue asks the server again before it sends anything.
		}
		if (!stale()) reportStoredBytes(item);
	}

	// Cancelling, pausing, or starting again while a start waits makes that start stale, so a file
	// never ends up with two transfers. Returns the start's staleness check.
	function claimStart(item) {
		const token = {};
		item.startToken = token;
		return () =>
			items.get(item.id) !== item || item.startToken !== token || item.status !== UPLOAD_STATUS.UPLOADING;
	}

	async function begin(item) {
		const stale = claimStart(item);
		item.fingerprint = item.fingerprint ?? (await fileFingerprint(item.file).catch(() => null));
		item.pendingKey = item.pendingKey ?? (await pendingKeyOf(item).catch(() => null));
		let unfinished;
		try {
			unfinished = await findUpload(item);
		} catch (cause) {
			// The lookup needs a sign-in; Continue repeats it, so the unfinished upload is still found.
			if (!stale()) setStatus(item, UPLOAD_STATUS.AWAITING_SIGN_IN, signInMessage(cause));
			return;
		}
		if (stale()) return;
		// The same file selected again while its first copy is still here is sent as its own upload.
		const free = (url) => (url && !drivenByAnotherItem(item, url) ? url : null);
		const found = free(unfinished?.url);
		const remembered = found ? null : free(pendingUrl(item));
		if (item.fileLost && !(found ?? remembered)) {
			// Nothing on the server to finish, and nothing to send.
			setStatus(item, UPLOAD_STATUS.FILE_NEEDED, FILE_NEEDED_MESSAGE);
			return;
		}
		item.recalled = Boolean(remembered);
		const partlyStored = found && unfinished.offset > 0 && unfinished.offset < item.file.size;
		if (partlyStored && callbacks.onResumeFound) {
			// The page tells the user that part of the file is stored, and starts the rest on their answer.
			item.acceptedBytes = unfinished.offset;
			// No transfer exists during the wait, so discard() needs the URL to delete the stored bytes.
			item.resumeUrl = found;
			notify('onProgress', item.id, item.name, unfinished.offset, item.file.size);
			await new Promise((resolve) => {
				item.confirmResume = resolve;
				notify('onResumeFound', item.id, item.name, unfinished.offset, item.file.size);
			});
			item.confirmResume = null;
			if (stale()) return;
			item.resumeUrl = null;
		}
		adoptUploadIdOf(item, found ?? remembered);
		item.upload = buildUpload(item, found ?? remembered);
		item.upload.start();
	}

	// A lost file fails every request like a lost connection, and its retries with it, so the transfer
	// is told first. It still asks the server: the server may hold the whole file, or answer for a
	// sign-in or an expiry. Only a request for more bytes leaves the upload waiting for its file.
	async function restart(item) {
		const stale = claimStart(item);
		const readable = await isReadable(item.file);
		if (stale()) return;
		item.fileLost = !readable;
		if (item.upload) item.upload.start();
		else begin(item);
	}

	// The bytes of another file would join the stored part, so only the same file continues the upload.
	async function continueWithFile(item, file) {
		const stale = claimStart(item);
		const fingerprint = await fileFingerprint(file).catch(() => null);
		if (stale()) return;
		if (!item.fingerprint) {
			// Name, size and date do not show that the content is the same.
			const message = `This browser cannot check that the selected file is ${item.name}. Cancel this upload, then upload the file again.`;
			setStatus(item, UPLOAD_STATUS.FILE_NEEDED, message);
			return;
		}
		if (fingerprint !== item.fingerprint) {
			const message = `This is not the file the upload started with. Select ${item.name} again to continue the upload.`;
			setStatus(item, UPLOAD_STATUS.FILE_NEEDED, message);
			return;
		}
		item.file = file;
		// A transfer keeps the File it was built with.
		if (item.upload) item.upload = buildUpload(item, item.upload.url);
		restart(item);
	}

	function discard(item) {
		items.delete(item.id);
		item.startToken = null;
		if (item.status !== UPLOAD_STATUS.COMPLETE) setPendingUrl(item, null);
		if (item.upload && item.status !== UPLOAD_STATUS.COMPLETE) {
			// Terminating deletes the bytes the server holds for the unfinished upload.
			item.upload.abort(true).catch(() => {});
		} else if (item.resumeUrl) {
			// Discarded while the page had not confirmed the resume: the found upload has no transfer to abort.
			Upload.terminate(item.resumeUrl, {
				retryDelays: [...retryDelays],
				...(httpStack ? { httpStack } : {}),
				onBeforeRequest(request) {
					Object.entries(requestHeaders()).forEach(([name, value]) => request.setHeader(name, value));
				},
			}).catch(() => {});
			item.resumeUrl = null;
		}
	}

	return {
		addFiles(fileList) {
			for (const file of Array.from(fileList || [])) {
				const message = refusal(file);
				if (message) {
					notify('onError', null, file.name, message);
					continue;
				}
				// `name` is the upload's name; a file selected again (continueWithFile) only gives its bytes.
				const item = {
					id: nextId++,
					uuid: newUploadId(),
					file,
					name: file.name,
					status: UPLOAD_STATUS.UPLOADING,
				};
				item.provisionalUuid = item.uuid;
				items.set(item.id, item);
				notify('onSubmitted', item.id, file.name);
				begin(item);
			}
		},
		pauseUpload(id) {
			const item = items.get(id);
			if (item?.status !== UPLOAD_STATUS.UPLOADING) return false;
			item.startToken = null;
			const aborted = item.upload?.abort();
			setStatus(item, UPLOAD_STATUS.PAUSED);
			reportStoredBytesAfterPause(item, aborted);
			return true;
		},
		/** Continues a paused upload, or one waiting for the user to sign in again. */
		continueUpload(id) {
			const item = items.get(id);
			if (![UPLOAD_STATUS.PAUSED, UPLOAD_STATUS.AWAITING_SIGN_IN].includes(item?.status)) return false;
			setStatus(item, UPLOAD_STATUS.UPLOADING);
			restart(item);
			return true;
		},
		/** Continues an upload that waits for its file (FILE_NEEDED) with that file selected again. */
		selectFileAgain(id, file) {
			const item = items.get(id);
			if (item?.status !== UPLOAD_STATUS.FILE_NEEDED || !file) return false;
			setStatus(item, UPLOAD_STATUS.UPLOADING);
			continueWithFile(item, file);
			return true;
		},
		/** Starts an upload that waits after onResumeFound. */
		confirmResume(id) {
			items.get(id)?.confirmResume?.();
		},
		/** Retries a failed upload from the server's offset, or sends an expired one again. */
		retry(id) {
			const item = items.get(id);
			if (![UPLOAD_STATUS.FAILED, UPLOAD_STATUS.EXPIRED].includes(item?.status)) return false;
			setStatus(item, UPLOAD_STATUS.UPLOADING);
			if (item.upload) item.upload.start();
			else begin(item);
			return true;
		},
		cancel(id) {
			const item = items.get(id);
			if (!item) return;
			discard(item);
			notify('onCancel', id);
		},
		/** Forgets one file without calling onCancel, so it no longer counts against the item limit. */
		remove(id) {
			const item = items.get(id);
			if (item) discard(item);
		},
		cancelAll() {
			[...items.keys()].forEach((id) => this.cancel(id));
		},
		/** Forgets every file without calling onCancel; unfinished uploads are deleted on the server. */
		reset() {
			[...items.values()].forEach(discard);
		},
		getFile: (id) => items.get(id)?.file,
		getSize: (id) => items.get(id)?.file.size,
		getUuid: (id) => items.get(id)?.uuid,
	};
}
