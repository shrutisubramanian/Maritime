/**
 * Vendor Agreement — content supplied by the owner.
 *
 * Source: Vendor Agreement.docx. Wording, clause numbering and headings are
 * kept exactly as supplied.
 */

export type AgreementBlock =
  | { kind: 'paragraph'; text: string }
  | { kind: 'list'; items: string[]; ordered?: boolean; start?: number; indent?: number };

export interface AgreementClause {
  number: number;
  heading: string;
  blocks: AgreementBlock[];
}

export interface AgreementSection {
  eyebrow: string;
  heading?: string;
  blocks?: AgreementBlock[];
  clauses: AgreementClause[];
}

export interface VendorAgreementDocument {
  eyebrow: string;
  title: string;
  intro?: string;
  sections: AgreementSection[];
  declarations: string[];
}

export const VENDOR_AGREEMENT: VendorAgreementDocument = {
  eyebrow: '01 / Service Providers & Suppliers',
  title: 'VENDOR AGREEMENT',
  sections: [
    {
      eyebrow: '01 / Parties',
      blocks: [
        {
          kind: 'paragraph',
          text: '**THIS VENDOR AGREEMENT** (“**Agreement**”) is made and executed at Mumbai on this ___ day of _______ 2026 (“**Execution Date**”) and effective from ___ day of________ 2026 (“**Effective Date**”):',
        },
        { kind: 'paragraph', text: '**BY AND BETWEEN**' },
        {
          kind: 'paragraph',
          text: '**___________**, a company incorporated under ___________________, and having its registered office at ___________________________, and bearing PAN: ______________ and, hereinafter referred to as “**Company**” (which expression shall unless repugnant to the context or meaning thereof mean and include its successors-in-interest and assigns) of the **FIRST PART**;',
        },
        { kind: 'paragraph', text: '**AND**' },
        {
          kind: 'paragraph',
          text: '**_________**, a company incorporated under the ________________, having its registered address at ____________________________ (hereinafter referred to as “**Vendor**”, which expression shall unless repugnant to the context or meaning thereof mean and include its successors-in-interest and permitted assigns) of the **SECOND PART**;',
        },
        {
          kind: 'paragraph',
          text: 'Where the context so requires, Company and Vendor shall be hereinafter referred to individually as “**Party**” and collectively as the “**Parties**”.',
        },
        { kind: 'paragraph', text: '**WHEREAS:**' },
        {
          kind: 'list',
          ordered: true,
          items: [
            'The Company inter-alia, carries on the business of _________.',
            'The Vendor is *inter alia* engaged in the business of ___________.',
            'The Vendor has approached the Company and represented that the Vendor possesses adequate skill, expertise and experience and is desirous of being engaged by Company for rendering the Services (*defined hereinafter*). Relying upon the representations of the Vendor, Company has agreed to engage the Vendor for and in relation to the services at the instance of Company, on the terms and conditions stated more particularly hereinafter.',
            'The Parties hereby wish to record in this Agreement, the terms and conditions upon which Company has agreed to engage the Services (*defined hereinafter*) of the Vendor, and the Vendor has accepted the same.',
          ],
        },
        {
          kind: 'paragraph',
          text: '**NOW, THEREFORE, IT IS HEREBY AGREED BY AND BETWEEN THE PARTIES HERETO AS FOLLOWS**:',
        },
      ],
      clauses: [],
    },
    {
      eyebrow: '02 / Terms and Conditions',
      clauses: [
        {
          number: 1,
          heading: 'SCOPE OF SERVICES',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'The Vendor shall render the services as mentioned and other terms and conditions mentioned under **Annexure I** and such other ancillary services on an exclusive basis during the Term of this Agreement as may be approved by Company from time to time (“**Services**”).',
                'The Vendor shall not subcontract any of its rights and/or obligations in this Agreement to any third party without the prior written approval of Company.',
              ],
            },
          ],
        },
        {
          number: 2,
          heading: 'OBLIGATION OF SERVICE PROVIDER',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'The Vendor shall obtain all the necessary licenses, permissions, approvals, consents from any third party which are required for providing the Services under this Agreement at its sole cost.',
                'The Vendor shall strictly adhere to the time frames and instructions given by Company and the general terms and conditions that are applicable to persons involved in creative design.',
                'The Vendor agrees and acknowledges that all the business decision rights and other rights in relation to the Services shall at all times vest exclusively with Company.',
                'The Vendor represents and warrants that all results of Services rendered by the Vendor shall be to the complete satisfaction of Company and in accordance with the requirement of Company.',
                'The Vendor undertakes and shall ensure that neither the Vendor nor any persons related to the Vendor make any false or wrongful representation including false representation that Vendor is an agent/affiliate of Company.',
              ],
            },
          ],
        },
        {
          number: 3,
          heading: 'CONSIDERATION',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'Subject to full, complete and timely rendition of Services by the Vendor to the complete satisfaction of the Company and as approved by the Company, the Vendor may be entitled to an a;;-inclusive amount mentioned in Annexure I below in the manner stated thereunder (“**Consideration**”). Company shall pay the Consideration to the Vendor within 30 (thirty) working days from the date of receipt of the correct, undisputed and original tax compliant invoice(s) by Company from the Vendor.',
                'The payment of the Consideration shall be subject to tax deduction at source under the provisions of the Income Tax Act, 1961 and the Vendor should be compliant of provisions of goods and service tax, as applicable.',
                'The Consideration mentioned hereinabove is the full and sufficient consideration for performance of the respective obligations by the Vendor to the Agreement. Each payment operates as full discharge of Company’s liability in respect of the invoices comprised thereunder. Company shall pay the applicable goods and services tax on the Consideration subject to the same reflecting on the Vendor’s GST portal. The stamp duty payable under this Agreement shall be borne equally by the Parties.',
              ],
            },
          ],
        },
        {
          number: 4,
          heading: 'INTELLECTUAL PROPERTY RIGHTS',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'Any work done by the Vendor under this Agreement and/or during the Term of the Agreement and/or in connection with Company including without limitation, any result of the Services by the Vendor during the course of rendering Services to Company, shall be the sole and exclusive property of Company. Therefore, the Vendor agrees that all the intellectual property rights in and to the Services shall fully and absolutely and solely and exclusively vest in Company on creation and that Company shall be the first owner of any intellectual property rights, copyright, database rights, design rights and other proprietary rights (if any) arising by virtue of this Agreement. Company shall have the sole and exclusive right to exploit the intellectual property rights in the Services and any product of such Services across all media, medium and technology (currently in use and/or that which may be invented in future) throughout the universe in perpetuity. The Vendor recognizes and acknowledges the value of the publicity and goodwill associated with the intellectual property and that, as between Company and the Vendor, Company exclusively owns such goodwill. The Parties agree that Intellectual Property means patents, trademarks, service marks, design rights (whether registrable or otherwise), copyright, database rights, rights in know-how, trade or business names and other similar rights or obligations, whether registrable or not, belonging to Company and includes the Confidential Information.',
              ],
            },
          ],
        },
        {
          number: 5,
          heading: 'CONFIDENTIALITY',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'Neither the Vendor, nor persons retained by Vendor shall not disclose or make available to any third party, or use for any business dealings or operations with clients other than Company, any information concerning Services rendered for Company hereunder or terms of this Agreement or any other confidential or proprietary materials as the Vendor or any employees of the Vendor may have gained access to, or any information or data concerning any aspect of Company and/its group company and/or its affiliate’s operations, existing or future business or any other information regarding. The Vendor and persons retained by the Vendor shall not issue any publicity relating to the Services provided by the Vendor and/or make any statements to the press or any media service regarding the Agreement and/or Company/its group company and/or its affiliates, or its operations and activities without prior written approval from Company. In the event of any breach or alleged breach by the Vendor and/or any other person, entity etc. associated with the Vendor, with respect to the confidentiality obligations mentioned hereunder, then the Company shall be entitled to claim liquidated damages to the extent of five times the Consideration mentioned hereunder. This shall be in addition to other rights and remedies available to the Company under law.',
              ],
            },
          ],
        },
        {
          number: 6,
          heading: 'TERM & TERMINATION',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                '**Term:** Term of the Agreement shall commence from the Effective Date and continue for such period as determined by Company in writing or unless terminated earlier in accordance with the terms of this Agreement.',
                '**Termination**: Company shall be entitled to suspend/terminate this Agreement in any of the following events:',
              ],
            },
            {
              kind: 'list',
              ordered: true,
              indent: 1,
              items: [
                'Company shall be entitled to terminate this Agreement immediately in the event the Vendor has committed a breach of the representations, warranties, obligations, terms and conditions under this Agreement and fails to cure such breach within 7 (seven) days after having received written notice from Company of the breach or default.',
                'Notwithstanding anything contained above, Company can terminate or suspend this Agreement by giving prior written notice of 7 (seven) days to Vendor without any cause.',
              ],
            },
            {
              kind: 'list',
              ordered: true,
              start: 3,
              items: [
                '**Consequences of Termination**: In the event of termination of this Agreement, the below mentioned consequences shall follow:',
              ],
            },
            {
              kind: 'list',
              ordered: true,
              indent: 1,
              items: [
                'In the event the Agreement is terminated due to the reasons not attributable to the Vendor, then all monies paid to the Vendor until such date of termination shall be considered as full and final. In the event the Agreement is terminated due to reasons attributable to the Vendor, then all monies paid to the Vendor until such date shall be returned to the Company within 7 (Seven) days of such termination. This shall be in addition to other rights and remedies available to the Company under law.',
                'The Vendor shall cease all activities related to providing Services.',
                'The Vendor shall return all Confidential Information, including all works and all materials and all other properties, documents, whatsoever which may be in the possession or under control of the Vendor and any other property of Company immediately without any demur or protest. The Vendor shall also certify to Company that the Vendor has retained no copies of the foregoing material.',
                'Notwithstanding the termination of this Agreement, the provisions of this Agreement, the nature of which should reasonably require the survival thereof shall survive the termination of this Agreement.',
              ],
            },
          ],
        },
        {
          number: 7,
          heading: 'SERVICE PROVIDER’S REPRESENTATIONS AND WARRANTIES',
          blocks: [
            {
              kind: 'list',
              ordered: true,
              items: [
                'It has all requisite corporate power and authority to enter into, and fully perform the Services pursuant to the Agreement.',
                'It has obtained all consents, licenses, permissions, authorizations, approvals, registrations, necessary for it to provide the Services at the location which the Vendor will be using for providing Services under this Agreement and shall maintain the same at all times throughout the Term.',
                'The Vendor shall at all times adhere to the creative decisions of Company in relation to the Services and any part thereof and shall not challenge the same in any manner whatsoever.',
                'Vendor shall not use derogatory remarks directly or indirectly against Company.',
                'The results of the Services as created/developed/designed by the Vendor are original and does not infringe any intellectual property right or any other right of any third-party.',
                'The Vendor shall not in any manner whatsoever circumvent or otherwise frustrate the intent of this Agreement.',
              ],
            },
          ],
        },
        {
          number: 8,
          heading: 'FORCE MAJEURE AND UNFORESEEN CIRCUMSTANCES',
          blocks: [
            {
              kind: 'paragraph',
              text: 'Neither Party hereto will be held responsible for any delay or failure in performance of any or all of the terms of this Agreement to the extent that such delay or failure is caused due to events beyond the control of the Party, including fire, flood, explosion, war, riot, embargo, government requirement, earthquakes, civil or military hostilities, Act of God or by public enemy, which occurs without the fault or negligence of a Party and which, by the exercise of reasonable diligence, such Party is unable to prevent but does not include any strikes, lock-outs or other labour or industrial disputes. In such case, the Party whose performance is affected or is likely to be affected thereby shall notify the other Party of the occurrence of such cause. If, as a consequence of such cause, performance by a Party under this Agreement shall be prevented for a period longer than by 1 (one) month, then the other Party shall have the right to immediately terminate this Agreement by providing a written notice. In case of such termination, all monies paid to the Vendor until such date shall be considered as full and final settlement and the Vendor and/or any person claiming through it shall not be entitled to any further monies.',
            },
          ],
        },
        {
          number: 9,
          heading: 'INDEMNIFICATION',
          blocks: [
            {
              kind: 'paragraph',
              text: 'The Vendor shall indemnify, defend and hold harmless Company, and/or its employees, officers, representatives, directors, agents etc., from and against any and all costs, loss, liabilities, damages and expenses, including, without limitation, interest, penalties, legal fees and third party fees, and all amounts paid in the services, defence, payment and/or settlement of any claim, action or proceeding, arising out of any third party claim(s) and/or notices and/or proceedings initiated by such third party in respect of or relating to the Services or this Agreement, including any act and/or omission by the Vendor and/or violation of any intellectual property rights of such third party by the Vendor or breach of any terms of the Agreement and/or any warranty, representation or undertaking made by the Vendor in this Agreement. In the event of any claim, Vendor will promptly adjust, settle, defend or otherwise dispose of such claim at its sole cost. If the Vendor is not diligently and continuously pursuing this matter, Company may take such action on behalf of itself and/ or as attorney for the Vendor, to adjust, settle, defend or otherwise dispose of such claim, in which case the Vendor shall, pay Company for any costs and penalties incurred thereof or such other indemnity in the amount thereof.',
            },
          ],
        },
        {
          number: 10,
          heading: 'WAIVER',
          blocks: [
            {
              kind: 'paragraph',
              text: 'The failure, with or without intent, of any of the Parties to insist upon the performance (in strict conformity with the literal requirements) by the other Party, of any term or stipulation of this Agreement, shall not be treated as, or be deemed to constitute, a modification of any terms or stipulations of this Agreement. Nor shall such failure or election be deemed to constitute a waiver of the right of such Party, at any time whatsoever thereafter, to insist upon performance by the other, strictly in accordance with any terms or provisions hereof. All terms, conditions and obligations under this Agreement shall remain in full force and effect at all times during the subsistence of this Agreement except where otherwise amended or modified by them by mutual written agreement.',
            },
          ],
        },
        {
          number: 11,
          heading: 'GOVERNING LAW AND JURISDICTION',
          blocks: [
            {
              kind: 'paragraph',
              text: 'This Agreement shall in all respects be governed by and interpreted for any and all purposes in accordance with the laws of India. The courts in Mumbai, India only, shall have exclusive jurisdiction of all disputes hereunder.',
            },
          ],
        },
        {
          number: 12,
          heading: 'SEVERABILITY',
          blocks: [
            {
              kind: 'paragraph',
              text: 'In the event that any term, condition, or provision of this Agreement is held to be a violation of any applicable law, statute, or regulation the same shall be deemed to be deleted from this Agreement and shall be of no force and effect and this Agreement shall remain in full force and effect as if such term, condition, or provision had not originally been contained in this Agreement.',
            },
          ],
        },
        {
          number: 13,
          heading: 'ASSIGNMENT',
          blocks: [
            {
              kind: 'paragraph',
              text: 'This Agreement is non-assignable by the Vendor. However, Company and any subsequent assignee may freely assign this Agreement and grant its rights and/or obligations hereunder, in whole or in part to any third party.',
            },
          ],
        },
        {
          number: 14,
          heading: 'NO ELECTION OF REMEDIES',
          blocks: [
            {
              kind: 'paragraph',
              text: 'The election by any Party to terminate this Agreement in accordance with the terms shall not be deemed as an election of remedies, and all remedies provided hereby or available at law or in equity shall survive any such termination.',
            },
          ],
        },
        {
          number: 15,
          heading: 'SURVIVAL',
          blocks: [
            {
              kind: 'paragraph',
              text: 'The provisions of this Agreement, which by their nature are intended to survive the termination or expiration of this Agreement shall survive the termination or expiration of this Agreement, as the case may be.',
            },
          ],
        },
      ],
    },
    {
      eyebrow: '03 / Execution',
      blocks: [
        {
          kind: 'paragraph',
          text: '**IN WITNESS WHEREOF** the Parties hereto have hereunto set their respective signatures on the day and year first hereinabove written.',
        },
        { kind: 'paragraph', text: 'By the within named Company' },
        { kind: 'paragraph', text: '**Name:**' },
        { kind: 'paragraph', text: '**Designation:**' },
        { kind: 'paragraph', text: '**Signed and Delivered**' },
        { kind: 'paragraph', text: 'By the within named “**Vendor**”' },
        { kind: 'paragraph', text: '**Name:**' },
        { kind: 'paragraph', text: '**Designation:**' },
      ],
      clauses: [],
    },
    {
      eyebrow: '04 / Annexure I',
      heading: 'ANNEXURE – I',
      blocks: [
        { kind: 'paragraph', text: '**SERVICES AND CONSIDERATION**' },
        {
          kind: 'paragraph',
          text: '**Services:** The Vendor shall ___________ as per the requirements of the Company to its complete satisfaction.',
        },
        {
          kind: 'paragraph',
          text: 'Consideration: Subject to Clause 3 above, the Company shall pay to the Vendor, an amount of Rs. _____________/- (Rupees __________________ only), (“**Consideration**”), which shall be paid in the following manner:',
        },
        {
          kind: 'paragraph',
          text: '__% of the Consideration shall be paid upon the execution of this Agreement;',
        },
        {
          kind: 'paragraph',
          text: '__% of the Consideration shall be paid upon _____________;',
        },
        {
          kind: 'paragraph',
          text: '__% of the Consideration shall be paid upon _____________.',
        },
      ],
      clauses: [],
    },
  ],
  declarations: [
    'I have read, understood and agree to Nhaav’s Vendor Agreement.',
    'I am authorised to accept these terms for the business I represent, or I am registering on my own behalf as an individual vendor.',
  ],
};
