import { cn } from '../../shared/utils/classNames';

export const MANAGE_FIELD_CLASS =
	'body-body-14-regular h-10 w-full rounded-ds-4 border border-border bg-bg-surface-raised px-3 text-text-strong placeholder:text-text-muted disabled:bg-bg-surface-muted disabled:text-text-disabled';

/** A select leaves room on the right for its arrow, so a long option doesn't run under it. */
export const MANAGE_SELECT_CLASS = `${MANAGE_FIELD_CLASS} pr-7`;

/** The card of filters above a manage table. */
export function ManageFilterCard({ children }) {
	return (
		<section
			aria-label="Filters"
			className="grid grid-cols-2 gap-3 rounded-lg border border-border-subtle bg-bg-surface-raised p-4 sm:grid-cols-[repeat(auto-fit,minmax(160px,1fr))] sm:gap-4"
		>
			{children}
		</section>
	);
}

/**
 * A labelled control in the filter card; `wide` spans two columns. The label sits in
 * its own box because legacy global CSS adds a bottom margin to a control after a label.
 */
export function ManageFilterField({ id, label, wide = false, children }) {
	return (
		<div className={cn(wide && 'col-span-2 max-sm:col-span-full')}>
			<div className="mb-1">
				<label htmlFor={id} className="body-body-12-medium block text-text-muted">
					{label}
				</label>
			</div>
			{children}
		</div>
	);
}
