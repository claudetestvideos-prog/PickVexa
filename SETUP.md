# PickVexa launch setup (one time, about 45 minutes)

Everything below is free except the web address (about $10 to $15 a year).

## 1. GitHub (holds the code and refreshes the odds)
1. Make a free account at github.com if you don't have one.
2. Connect it to Claude: https://claude.ai/connect-github. Claude then creates a private repository called `pickvexa` and uploads the site.
3. Add your Odds API key: in the repository, Settings > Secrets and variables > Actions > New repository secret. Name `ODDS_API_KEY`, value = your key. (Claude can do this step for you once GitHub is connected.)

## 2. Cloudflare Pages (puts the site on the internet)
1. Make a free account at dash.cloudflare.com.
2. Workers & Pages > Create > Pages > Connect to Git > pick `pickvexa`.
3. Framework preset: None. Build command: leave empty. Build output directory: `site`. Save and Deploy.
4. Your site is live at `https://pickvexa.pages.dev` (or a similar name Cloudflare shows you).

## 3. Supabase (sign-up and log-in)
1. Make a free account at supabase.com and create a project named `pickvexa` (pick the US East region; save the database password somewhere safe, you won't need it day to day).
2. Project Settings > API: copy the **Project URL** and the **anon public** (or "publishable") key and send them to Claude. These two are meant to be public. Never send the "service_role" or "secret" key.
3. Authentication > URL Configuration: Site URL = your site address (step 2.4, later your own domain). Add the same address to Redirect URLs.
4. Email sign-in links: Supabase's built-in email only delivers to your own team, so real users need an email service. Sign up for Resend (free, 3,000 emails a month), verify your domain there, then Authentication > Emails > SMTP Settings: host `smtp.resend.com`, port 465, user `resend`, password = your Resend API key, sender `PickVexa <login@yourdomain.com>`.

## 4. Google sign-in
1. console.cloud.google.com > create project `PickVexa`.
2. Google Auth Platform > Branding: app name PickVexa, your support email. Audience: External. Publish the app.
3. Clients > Create client > Web application. Authorized redirect URI: `https://<your-project>.supabase.co/auth/v1/callback` (Supabase shows the exact one under Authentication > Sign In / Providers > Google).
4. Copy the Client ID and Client secret into that Supabase Google page and turn Google on.

## 5. Your own web address
1. In Cloudflare: Domain Registration > Register Domains, search for a name (for example pickvexa.com) and buy it (sold at cost, about $10 to $15 a year).
2. Workers & Pages > pickvexa > Custom domains > add it. Cloudflare sets it up automatically.
3. Update the Supabase Site URL and Redirect URLs (step 3.3) to the new address.

## Before promoting it widely
Some states require a license for sites that earn money from sportsbook referrals (for example New Jersey and Pennsylvania vendor registration). Worth a check before adding affiliate links.
