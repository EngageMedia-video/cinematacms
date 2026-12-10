import { useEffect, useRef, useState } from 'react';
import { MANAGE_FIELD_CLASS, MANAGE_SELECT_CLASS, ManageFilterCard, ManageFilterField } from '../../manage';
import { SORT_OPTIONS } from '../filters';

const SEARCH_DELAY_MS = 300;

export function FilmImpactFilters({ filters, categories, onChange }) {
	const [search, setSearch] = useState(filters.search);
	const searchTimer = useRef(null);
	// The timer calls the latest onChange, so a tab or filter picked while it waits is kept.
	const latestOnChange = useRef(onChange);

	useEffect(() => {
		latestOnChange.current = onChange;
	});
	useEffect(() => () => window.clearTimeout(searchTimer.current), []);

	// Search waits for a pause in typing, so each keystroke does not reload the list.
	function changeSearch(event) {
		const value = event.target.value;
		setSearch(value);
		window.clearTimeout(searchTimer.current);
		searchTimer.current = window.setTimeout(
			() => latestOnChange.current({ search: value.trim() }),
			SEARCH_DELAY_MS
		);
	}

	return (
		<ManageFilterCard>
			<ManageFilterField id="film-impact-search" label="Search" wide>
				<input
					id="film-impact-search"
					type="search"
					className={MANAGE_FIELD_CLASS}
					placeholder="Search title, details, film, or user"
					value={search}
					onChange={changeSearch}
				/>
			</ManageFilterField>
			<ManageFilterField id="film-impact-category" label="Category">
				<select
					id="film-impact-category"
					className={MANAGE_SELECT_CLASS}
					value={filters.category}
					onChange={(event) => onChange({ category: event.target.value })}
				>
					<option value="">All categories</option>
					{categories.map((category) => (
						<option key={category.value} value={category.value}>
							{category.label}
						</option>
					))}
				</select>
			</ManageFilterField>
			<ManageFilterField id="film-impact-from" label="Event date from">
				<input
					id="film-impact-from"
					type="date"
					className={MANAGE_FIELD_CLASS}
					value={filters.from}
					max={filters.to || undefined}
					onChange={(event) => onChange({ from: event.target.value })}
				/>
			</ManageFilterField>
			<ManageFilterField id="film-impact-to" label="Event date to">
				<input
					id="film-impact-to"
					type="date"
					className={MANAGE_FIELD_CLASS}
					value={filters.to}
					min={filters.from || undefined}
					onChange={(event) => onChange({ to: event.target.value })}
				/>
			</ManageFilterField>
			<ManageFilterField id="film-impact-sort" label="Sort by">
				<select
					id="film-impact-sort"
					className={MANAGE_SELECT_CLASS}
					value={filters.sort}
					onChange={(event) => onChange({ sort: event.target.value })}
				>
					{SORT_OPTIONS.map((option) => (
						<option key={option.value} value={option.value}>
							{option.label}
						</option>
					))}
				</select>
			</ManageFilterField>
		</ManageFilterCard>
	);
}
