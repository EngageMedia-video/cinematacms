import { apiFetch } from '../shared/utils/api';

export class FilmImpactRequestError extends Error {
	constructor(message, { status, fieldErrors = null } = {}) {
		super(message);
		this.status = status;
		this.fieldErrors = fieldErrors;
	}
}

async function readJson(response) {
	return response.json().catch(() => null);
}

export async function fetchEntries(apiUrl, params, signal) {
	const response = await apiFetch(`${apiUrl}?${params}`, { signal });
	if (!response.ok) throw new FilmImpactRequestError('The entries did not load.', { status: response.status });
	return response.json();
}

export async function fetchEntry(apiUrl, uid, signal) {
	const response = await apiFetch(`${apiUrl}/${uid}`, { signal });
	if (!response.ok) throw new FilmImpactRequestError('The entry did not load.', { status: response.status });
	return response.json();
}

export async function updateEntry(apiUrl, uid, changes) {
	const response = await apiFetch(`${apiUrl}/${uid}`, { method: 'PATCH', body: changes });
	const data = await readJson(response);
	if (!response.ok) {
		throw new FilmImpactRequestError('The entry was not saved.', {
			status: response.status,
			fieldErrors: response.status === 400 ? data : null,
		});
	}
	return data;
}

export async function deleteEntry(apiUrl, uid) {
	const response = await apiFetch(`${apiUrl}/${uid}`, { method: 'DELETE' });
	if (!response.ok) throw new FilmImpactRequestError('The entry was not deleted.', { status: response.status });
}
