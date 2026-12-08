import { keepPreviousData, useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import { deleteEntry, fetchEntries, fetchEntry, updateEntry } from './api';
import { filtersToApiParams } from './filters';

export const LIST_KEY = ['film-impact', 'list'];
const entryKey = (uid) => ['film-impact', 'entry', uid];
const SAVE_KEY = ['film-impact', 'save'];

export function listKeyFor(filters) {
	return [...LIST_KEY, filtersToApiParams(filters).toString()];
}

export function useEntries(apiUrl, filters) {
	const queryKey = listKeyFor(filters);
	return useQuery({
		queryKey,
		queryFn: ({ signal }) => fetchEntries(apiUrl, queryKey[2], signal),
		placeholderData: keepPreviousData,
	});
}

/** One entry, for an old edit link to an entry that is not on the list's current page. */
export function useEntry(apiUrl, uid, { enabled }) {
	return useQuery({
		queryKey: entryKey(uid),
		queryFn: ({ signal }) => fetchEntry(apiUrl, uid, signal),
		enabled: Boolean(uid) && enabled,
	});
}

function moveCount(counts, from, to) {
	if (!counts || from === to) return counts;
	return { ...counts, [from]: Math.max(0, (counts[from] ?? 0) - 1), [to]: (counts[to] ?? 0) + 1 };
}

/**
 * Saves changes to one entry. The row is replaced in the list on screen and the
 * tab counts follow its status, but the list is not reloaded: an entry whose
 * status changed stays in view until the tab, filters or page change. An edit to
 * another field while a search, category or date filter is on can move the entry
 * in or out of those filters, so then the list reloads for counts that match. It
 * also reloads when it doesn't show the entry, and when the save cut short a reload.
 * The list updated is the one in view when the save started, even if the manager has
 * changed the view since.
 */
export function useSaveEntry(apiUrl, filters) {
	const queryClient = useQueryClient();
	const view = {
		listKey: listKeyFor(filters),
		filtered: Boolean(filters.search || filters.category || filters.from || filters.to),
	};
	return useMutation({
		mutationKey: SAVE_KEY,
		mutationFn: ({ entry, changes }) => updateEntry(apiUrl, entry.uid, changes),
		// The callbacks below run with the latest render's filters, so the view is kept here.
		onMutate: () => view,
		onSuccess: async (saved, { changes }, { listKey, filtered }) => {
			// A list or entry request that started before the save would answer with the old entry.
			// A reload of the list, such as the one that refills the page after a delete, starts
			// again once the save is in.
			const reloading = queryClient.isFetching({ queryKey: listKey, exact: true }) > 0;
			await Promise.all([
				queryClient.cancelQueries({ queryKey: LIST_KEY }),
				queryClient.cancelQueries({ queryKey: entryKey(saved.uid) }),
			]);
			queryClient.invalidateQueries({ queryKey: listKey, exact: true, refetchType: 'none' });
			// Any other list loads again if it is on screen, such as one the manager moved to
			// while the save was on its way, whose request was just dropped.
			queryClient.invalidateQueries({
				queryKey: LIST_KEY,
				predicate: (query) => query.queryKey[2] !== listKey[2],
			});
			queryClient.setQueryData(entryKey(saved.uid), saved);
			// The counts move from the status the list shows, which a reload during the save may
			// already have changed. An entry the list doesn't show leaves the list to load again.
			let listed = false;
			queryClient.setQueryData(listKey, (data) => {
				const listedRow = data?.results.find((row) => row.uid === saved.uid);
				if (!listedRow) return undefined;
				listed = true;
				return {
					...data,
					results: data.results.map((row) => (row.uid === saved.uid ? saved : row)),
					counts: moveCount(data.counts, listedRow.status, saved.status),
				};
			});
			if (reloading || !listed || (filtered && Object.keys(changes).some((field) => field !== 'status'))) {
				queryClient.invalidateQueries({ queryKey: listKey, exact: true });
			}
		},
	});
}

/**
 * The uids of the entries whose save is on its way. A mutation's own state follows only its
 * latest save, so a second save would hide the first one.
 */
export function useSavingUids() {
	return useMutationState({
		filters: { mutationKey: SAVE_KEY, status: 'pending' },
		select: (mutation) => mutation.state.variables.entry.uid,
	});
}

/**
 * Deletes one entry. Its row leaves the list on screen at once, then the list reloads,
 * so the page refills and the tab counts match the server, even for an entry an old
 * edit link opened from outside the list.
 */
export function useDeleteEntry(apiUrl, listKey) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (entry) => deleteEntry(apiUrl, entry.uid),
		onSuccess: (_result, entry) => {
			queryClient.removeQueries({ queryKey: entryKey(entry.uid) });
			queryClient.setQueryData(listKey, (data) => {
				if (!data?.results.some((row) => row.uid === entry.uid)) return data;
				const counts = data.counts && {
					...data.counts,
					[entry.status]: Math.max(0, (data.counts[entry.status] ?? 0) - 1),
					all: Math.max(0, (data.counts.all ?? 0) - 1),
				};
				return {
					...data,
					count: Math.max(0, data.count - 1),
					results: data.results.filter((row) => row.uid !== entry.uid),
					counts,
				};
			});
			queryClient.invalidateQueries({ queryKey: LIST_KEY });
		},
	});
}
