# Connect your accounts

Rendering videos and converting projects work without any account. Connect only what you use:

- [YouTube](#youtube), to upload beats
- [BeatStars](#beatstars), to publish beats there too
- [Buffer](#buffer), to schedule reels

The top of the window shows all three. A green check means you're connected. If there's a button instead, click it to connect.

## YouTube

YouTube only lets an app upload through a Google Cloud project. You make your own, once. It's free and takes about 10 minutes.

**Make the project**

1. Open the [Google Cloud Console](https://console.cloud.google.com) and create a project. Any name works.
2. Search for **YouTube Data API v3** and click **Enable**.
3. Open **Google Auth Platform**. Fill in an app name and your email, and choose **External** as the audience.
4. Under **Audience**, click **Publish app**. If you skip this, Google signs you out every 7 days.
5. Under **Clients**, click **Create client**, choose **Desktop app**, and download the JSON file.

Google may suggest that you get the app verified. You don't need that for your own use.

**Sign in**

1. In Runout, open **Settings**. Under YouTube, click **Choose client file** and pick the JSON file.
2. Click **Sign in to YouTube**. Your browser opens.
3. Google says it hasn't verified the app. That's right, because it's yours. Click **Advanced**, then the link to your app.
4. Tick both boxes: one is for uploading, the other lets **Continue my schedule** see your scheduled videos.

Runout comes back to the front when you're signed in.

**Already set up, and signed out every week?** Do step 4 of the first list, then sign out in Runout and sign in once more.

## BeatStars

1. Install [Google Chrome](https://www.google.com/chrome/) if you don't have it.
2. Click **Connect BeatStars** at the top of the window. A Chrome window opens.
3. Log in there. The window closes by itself when you're connected.

To use another account, click **Disconnect** in the **Beats** tab first.

BeatStars has no official way for apps to upload, so Runout works BeatStars Studio in Chrome for you, in the background. Their
terms limit automated tools, so using this is your call. To leave it out, untick **Publish beats that have no link yet**.

## Buffer

1. Make a [Buffer](https://buffer.com) account and connect TikTok, YouTube, and Instagram (a business or creator account).
2. [Create an API key](https://publish.buffer.com/settings/api).
3. In Runout, click **Connect Buffer**, paste the key and click **Save**. Runout checks with Buffer that the key works.
