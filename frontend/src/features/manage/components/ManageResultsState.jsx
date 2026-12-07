import { ManageButton } from './ManageButton';

/** Loading, error and empty states in place of a manage table. */
export function ManageResultsState({ state, emptyTitle, emptyHint, errorTitle, onRetry }) {
	if (state === 'loading') {
		return (
			<p role="status" className="body-body-14-regular m-0 px-4 py-12 text-center text-text-muted">
				Loading entries…
			</p>
		);
	}
	if (state === 'error') {
		return (
			<div role="alert" className="flex flex-col items-center gap-3 px-4 py-12 text-center">
				<p className="heading-h6-20-bold m-0 text-text-strong">{errorTitle}</p>
				<ManageButton variant="secondary-outline" size="sm" onClick={onRetry}>
					Try again
				</ManageButton>
			</div>
		);
	}
	return (
		<div className="flex flex-col items-center gap-2 px-4 py-12 text-center">
			<p className="heading-h6-20-bold m-0 text-text-strong">{emptyTitle}</p>
			{emptyHint ? <p className="body-body-14-regular m-0 text-text-muted">{emptyHint}</p> : null}
		</div>
	);
}
