# Projects

A project is a saved design: every setting on a Create tab and the asset it uses. Save one to come back to a design later, or to send it to someone.

![The Projects tab with saved designs](../assets/wiki-projects.webp)

## Save and open

1. On any Create tab, press **Save Project** and give it a name.
2. Open it again from the **Projects** tab with **Open**.

A project keeps every picture the disc used (both eyes, a separate depth map, up to four tilt pictures), the shader and the BD-R options. The forms show one asset: HoloBurn keeps the others for **Generate** until you pick another asset. If an asset is no longer in the library, pick it again before you generate. If the project's disc preset is not on this HoloBurn, a message says which preset the form uses instead. While a tab shows an opened or saved project, changing a default in **Settings** does not change its values. A project also remembers whether [Mixtape](Mixtape.md) was on: **Open** sets the Mixtape switch of that tab to the same choice, and when an AI assistant regenerates it, HoloBurn adds the Mixtape files that are staged at that time. An imported project is always one of your own, never **auto**.

The **Projects** tab only lists designs you saved or imported. You can still get back to any disc you built: press **Reopen** next to it on **ISOs & Burn**.

The list starts with the newest project. Use **Sort** to order it by name, the buttons beside it to show one type of disc, and the search box to find a project by name, asset or preset.

## Projects that make themselves

After a 3D hologram, tilt, 2D art or zoetrope build, HoloBurn saves a project for you, one per asset and type, and marks it **auto**. This links every disc image to the settings that made it, which is how a burned disc leads back to its design ([Disc ID](Disc-ID.md)).

Rename an automatic project or save changes to it and it becomes yours: the badge goes away and HoloBurn never overwrites it. Your own projects are never overwritten either. Test discs get none.

A project is small, and an ISO takes 4.7 GB. When a disc is burned and good, save the project and delete the ISO. **Clean ISOs** on the **ISOs & Burn** tab does this for every burned ISO that can be rebuilt, and **Rebuild** on its entry opens the project again ([details](Burning-and-Viewing.md#clean-isos)).

## Share a design

**.holoburn** saves the design as one file. It contains the settings, the model or image, and your custom shader if you used one. It holds what the form shows now, under the name in the form. It does not change or add a saved project. Every picture the project uses goes into the file. Use **Import .holoburn** on the **Projects** tab to open it on another machine.

- The receiver should change the **Disc Preset** to one for their own discs.
- The file includes the original model. Check its licence before you pass it on.
- A `.holoburn` file may hold up to 1 GB unpacked and 5000 files. If it is damaged, HoloBurn says so and imports nothing.
- `.holodisc` files from before version 1.3 can't be imported any more.
