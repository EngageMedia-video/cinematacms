/** Breadcrumb, title and description at the top of every manage page. */
export function ManagePageHeader({ title, description }) {
	return (
		<header className="flex flex-col gap-2">
			<nav aria-label="Breadcrumb">
				<ol className="body-body-12-regular m-0 flex list-none gap-1 p-0 text-text-muted">
					<li>Manage</li>
					<li aria-hidden="true">/</li>
					<li aria-current="page">{title}</li>
				</ol>
			</nav>
			<h1 className="heading-h4-32-bold m-0 text-text-strong">{title}</h1>
			{description ? (
				<p className="body-body-14-regular m-0 max-w-[72ch] text-text-muted">{description}</p>
			) : null}
		</header>
	);
}
