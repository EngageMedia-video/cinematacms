import PropTypes from 'prop-types';
import { useEffect, useId, useMemo, useState } from 'react';
import { Button, ConfirmationDialogContent, Dialog, DialogClose } from '../../../shared/components';
import { cn } from '../../../shared/utils/classNames';
import { AddImpactDialog } from './AddImpactDialog';
import { ImpactEmptyState, PlaylistsEmptyState } from './ImpactEmptyState';
import { ImpactEntry } from './ImpactEntry';
import { IMPACT_GROUP_PREVIEW_COUNT, ImpactGroup, ImpactPlaylistItem } from './ImpactGroup';
import { getImpactPlaylists, groupImpactEntries } from './utils/groupImpactEntries';

const ADD_BUTTON_CLASSES =
	'h-10 shrink-0 justify-center bg-bg-secondary px-4 py-0 text-text-on-primary hover:bg-bg-secondary-hover focus-visible:ring-2 focus-visible:ring-ring-focus';

function previewOf(items, expanded) {
	return expanded ? items : items.slice(0, IMPACT_GROUP_PREVIEW_COUNT);
}

export function CommunityImpactSection({
	canAdd = true,
	description = 'For filmmakers & viewers. A list of where the film has been screened, written about, taught, or recognised',
	entries = {},
	onAddImpact,
	onAddToPlaylist,
	onDeleteImpact,
	onEditImpact,
	onSubmitErrorClear,
	onThankImpact,
	submitError = null,
	submitStatus = 'idle',
	title = "Film's Impact",
}) {
	const [dialogOpen, setDialogOpen] = useState(false);
	// The entry being edited; null while the dialog adds a new impact.
	const [editingEntry, setEditingEntry] = useState(null);
	const [deletingEntry, setDeletingEntry] = useState(null);
	const [expandedGroups, setExpandedGroups] = useState(() => new Set());
	const headingId = useId();
	const groups = useMemo(() => groupImpactEntries(entries), [entries]);
	const { playlists, count: playlistCount } = useMemo(() => getImpactPlaylists(entries), [entries]);

	useEffect(() => {
		if (submitStatus === 'success') {
			setDialogOpen(false);
		}
	}, [submitStatus]);

	function openAddDialog() {
		setEditingEntry(null);
		setDialogOpen(true);
	}

	function openEditDialog(entry) {
		setEditingEntry(entry);
		setDialogOpen(true);
	}

	function handleSubmit(values) {
		if (editingEntry) {
			onEditImpact?.(editingEntry, values);
		} else {
			onAddImpact?.(values);
		}
	}

	function confirmDelete() {
		if (deletingEntry) {
			onDeleteImpact?.(deletingEntry);
		}
		setDeletingEntry(null);
	}

	function toggleGroup(key) {
		setExpandedGroups((current) => {
			const next = new Set(current);
			if (next.has(key)) {
				next.delete(key);
			} else {
				next.add(key);
			}
			return next;
		});
	}

	function renderPlaylists() {
		const expanded = expandedGroups.has('saves');

		return (
			<ImpactGroup
				title="Playlists"
				iconKey="saves"
				count={playlistCount}
				// An empty card fills its column, so it ends level with the impacts beside it.
				className={playlists.length ? undefined : 'min-h-[360px] flex-1'}
				emptyState={playlists.length ? null : <PlaylistsEmptyState onAddToPlaylist={onAddToPlaylist} />}
				expanded={expanded}
				showToggle={playlists.length > IMPACT_GROUP_PREVIEW_COUNT}
				onToggleExpanded={() => toggleGroup('saves')}
			>
				{previewOf(playlists, expanded).map((playlist) => (
					<ImpactPlaylistItem key={playlist.friendly_token ?? playlist.url} playlist={playlist} />
				))}
			</ImpactGroup>
		);
	}

	return (
		<section aria-labelledby={headingId} className="@container flex w-full flex-col gap-4 text-text">
			<h2 id={headingId} className="sr-only">
				{title}
			</h2>

			<div className="flex items-start justify-between gap-4 @lg:items-center">
				<p className="body-body-14-regular m-0 max-w-[697px] text-text-muted">{description}</p>

				{canAdd ? (
					<Button className={ADD_BUTTON_CLASSES} onClick={openAddDialog}>
						ADD IMPACT
					</Button>
				) : null}
			</div>

			<hr className="m-0 border-0 border-t border-border" />

			{/* Impacts and playlists sit side by side once there is room, so the taller of the two sets
			    the height instead of both stacking. Only the empty PLAYLISTS card stretches to it. */}
			<div className="grid grid-cols-1 gap-4 @2xl:grid-cols-3">
				<div className="flex flex-col gap-5 @2xl:col-span-2 @2xl:self-start">
					{groups.length ? (
						groups.map((group) => {
							const expanded = expandedGroups.has(group.key);

							return (
								<ImpactGroup
									key={group.key}
									title={group.title}
									iconKey={group.key}
									count={group.entries.length}
									expanded={expanded}
									showToggle={group.entries.length > IMPACT_GROUP_PREVIEW_COUNT}
									onToggleExpanded={() => toggleGroup(group.key)}
								>
									{previewOf(group.entries, expanded).map((entry) => (
										<ImpactEntry
											key={entry.uid ?? `${entry.category}-${entry.title}`}
											entry={entry}
											onEdit={onEditImpact ? openEditDialog : undefined}
											onDelete={onDeleteImpact ? setDeletingEntry : undefined}
											onThank={onThankImpact}
										/>
									))}
								</ImpactGroup>
							);
						})
					) : (
						<ImpactEmptyState canAdd={canAdd} onAddImpact={openAddDialog} />
					)}
				</div>
				<div className={cn('flex flex-col', playlists.length && '@2xl:self-start')}>{renderPlaylists()}</div>
			</div>

			<AddImpactDialog
				open={dialogOpen}
				impact={editingEntry}
				onClose={() => {
					setDialogOpen(false);
					if (submitError) {
						onSubmitErrorClear?.();
					}
				}}
				onSubmit={handleSubmit}
				onSubmitErrorClear={onSubmitErrorClear}
				submitError={submitError}
				submitting={submitStatus === 'submitting'}
			/>

			<Dialog
				open={Boolean(deletingEntry)}
				onOpenChange={(nextOpen) => {
					if (!nextOpen) {
						setDeletingEntry(null);
					}
				}}
			>
				{deletingEntry ? (
					<ConfirmationDialogContent
						title="Delete this impact?"
						subtitle={`“${deletingEntry.title}” will be removed from this film's Community Impact. This cannot be undone.`}
						actions={
							<>
								<DialogClose asChild>
									<Button variant="secondary" className="h-10 px-4 py-0">
										CANCEL
									</Button>
								</DialogClose>
								<Button
									className="h-10 bg-bg-danger px-4 py-0 text-text-on-primary hover:bg-bg-danger-hover"
									onClick={confirmDelete}
								>
									DELETE
								</Button>
							</>
						}
					/>
				) : null}
			</Dialog>
		</section>
	);
}

const entryShape = PropTypes.shape({
	category: PropTypes.string,
	title: PropTypes.string.isRequired,
	uid: PropTypes.string,
});

const entryCategoryShape = PropTypes.oneOfType([
	PropTypes.arrayOf(entryShape),
	PropTypes.shape({
		entries: PropTypes.arrayOf(entryShape),
		totalCount: PropTypes.number,
	}),
]);

CommunityImpactSection.propTypes = {
	canAdd: PropTypes.bool,
	description: PropTypes.string,
	title: PropTypes.string,
	entries: PropTypes.shape({
		academic: PropTypes.oneOfType([PropTypes.arrayOf(entryShape), PropTypes.object]),
		article: entryCategoryShape,
		award: entryCategoryShape,
		featured: entryCategoryShape,
		curated: entryCategoryShape,
		referenced: entryCategoryShape,
		saves: PropTypes.shape({
			lastEventAt: PropTypes.string,
			playlists: PropTypes.arrayOf(
				PropTypes.shape({
					add_date: PropTypes.string,
					curator_name: PropTypes.string,
					friendly_token: PropTypes.string,
					title: PropTypes.string.isRequired,
					url: PropTypes.string,
				})
			),
			totalCount: PropTypes.shape({
				playlists: PropTypes.number,
				saves: PropTypes.number,
			}),
		}),
		screening: entryCategoryShape,
		teaching: entryCategoryShape,
	}),
	onAddImpact: PropTypes.func,
	// Opens the save-to-playlist dialog; without it the empty PLAYLISTS card offers no button.
	onAddToPlaylist: PropTypes.func,
	onDeleteImpact: PropTypes.func,
	onEditImpact: PropTypes.func,
	onSubmitErrorClear: PropTypes.func,
	onThankImpact: PropTypes.func,
	submitError: PropTypes.shape({
		field: PropTypes.string,
		message: PropTypes.string.isRequired,
	}),
	submitStatus: PropTypes.oneOf(['idle', 'submitting', 'success', 'error']),
};
