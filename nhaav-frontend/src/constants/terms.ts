/**
 * Legal Notice & Terms of Use.
 *
 * One document for every visitor and account type: clients, suppliers and
 * service providers all accept the same notice, because the obligations it
 * describes (verification, external payments, procurement, liability) apply to
 * the platform as a whole rather than to one side of the marketplace.
 *
 * Section titles carry no numbers — the /terms page numbers them in order, so
 * adding or removing a clause never leaves the sequence out of step. Nothing
 * else in the app should hard-code this text.
 */

export interface TermsSection {
  title: string;
  paragraphs: string[];
  points?: string[];
  /** Paragraphs that belong after the bullet list. */
  afterPoints?: string[];
}

export interface TermsDocument {
  title: string;
  updated: string;
  /** Acceptance and variation clauses, shown before the numbered sections. */
  intro?: string[];
  sections: TermsSection[];
}

export const TERMS_UPDATED = '1 December 2026';

export const TERMS_DOCUMENT: TermsDocument = {
  title: 'Legal Notice & Terms of Use',
  updated: TERMS_UPDATED,
  intro: [
    'By accessing, browsing, registering for, or using the Nhaav website, platform, marketplace, or any related services (collectively, the \u201cPlatform\u201d), you acknowledge that you have read, understood, and agree to be bound by these Legal Notice and Terms of Use (the \u201cTerms\u201d).',
    'If you do not agree to these Terms, you should not access or use the Platform.',
    'Nhaav may modify, update, or replace these Terms from time to time. Any revised version will be published on the Platform and will become effective upon posting, unless otherwise stated. Your continued use of the Platform after such changes constitutes your acceptance of the revised Terms.',
  ],
  sections: [
    {
      title: 'About Nhaav',
      paragraphs: [
        'Nhaav is a B2B maritime discovery, supplier and service-provider verification, and procurement-request platform.',
        'The Platform is intended to help businesses, ship owners, operators, procurement teams, suppliers, service providers, and other maritime industry participants discover relevant business counterparties and submit or respond to procurement and service requests.',
        'Nhaav is a discovery, verification, and procurement-request platform. Unless expressly stated otherwise, Nhaav does not itself act as the buyer, seller, supplier, service provider, agent, broker, or contracting party in transactions between Platform users.',
        'Any commercial transaction, contract, purchase, service engagement, payment, delivery, performance, or other business arrangement between users is entered into directly between the relevant parties.',
      ],
    },
    {
      title: 'User Accounts and Information',
      paragraphs: [
        'Certain Platform features require registration and an account.',
        'You are responsible for providing information that is accurate, complete, and current and for keeping your account credentials secure. You must not impersonate another person or entity or provide misleading information about your identity, company, qualifications, services, capabilities, or business status.',
        'Where applicable, Nhaav may request company information, registration details, identification documents, certificates, licences, payment records, or other supporting documentation for verification and onboarding purposes.',
        'Submission of information or documents does not automatically constitute approval or verification. Nhaav may review, reject, request clarification regarding, or require additional information in connection with an account, company profile, document, payment verification, listing, or other Platform activity.',
      ],
    },
    {
      title: 'Company Profiles and Verification',
      paragraphs: [
        'Information displayed in public company profiles may include business and professional information submitted by users and approved or published through the Platform.',
        'A verified, approved, or similar status indicates that Nhaav has completed the applicable verification process based on information or documentation made available to it at the relevant time. Such status does not constitute a guarantee, certification, endorsement, recommendation, or warranty of the user\u2019s financial standing, commercial reliability, technical capability, quality of work, solvency, performance, or future conduct.',
        'Verification may expire, be suspended, withdrawn, or require renewal where applicable.',
        'Users are responsible for ensuring that information submitted to Nhaav remains accurate and up to date.',
      ],
    },
    {
      title: 'Marketplace and Business Counterparties',
      paragraphs: [
        'The Platform may display information concerning suppliers, service providers, ship owners, operators, procurement opportunities, and other business participants.',
        'Nhaav does not guarantee that any particular company, supplier, service provider, procurement request, quotation, product, service, capability, qualification, representation, or business opportunity is suitable, available, genuine, accurate, complete, or commercially viable.',
        'Users are responsible for performing their own commercial, legal, technical, financial, sanctions, compliance, and other due diligence before entering into any business relationship or transaction.',
        'Nhaav does not guarantee the performance, conduct, solvency, quality, delivery, pricing, legality, or contractual compliance of any Platform user or third party.',
      ],
    },
    {
      title: 'Procurement Requests and Quotations',
      paragraphs: [
        'Where the Platform permits users to submit procurement or service requests and receive quotations or responses, Nhaav provides the relevant digital functionality and discovery mechanism.',
        'Submission or receipt of a request, quotation, response, or notification does not by itself create a contract between Nhaav and any user or between participating users.',
        'Users are solely responsible for evaluating quotations, negotiating commercial terms, entering into contracts where applicable, and determining whether a counterparty is appropriate for their requirements.',
        'Nhaav does not guarantee that a request will receive quotations, that a quotation will be accepted, or that a requested product or service will ultimately be supplied or performed.',
      ],
    },
    {
      title: 'Fees, External Payments and Payment Verification',
      paragraphs: [
        'Certain Nhaav services may require applicable fees, subscriptions, listing fees, profile-visibility fees, or other charges as displayed on the Platform.',
        'Nhaav does not provide an online payment gateway or process card, UPI, or other online payments through the Platform unless expressly stated otherwise.',
        'Where payment is required, the applicable payment is made separately and outside the Platform, using the bank-transfer or other payment instructions officially provided by Nhaav.',
        'After making an external payment, the relevant user may be required to submit payment information and proof of payment through the Platform, which may include a transaction reference/UTR and a receipt, screenshot, or other supported document.',
        'Submission of payment information or proof does not itself constitute payment verification or approval. Nhaav may review the submitted information and independently verify the payment before approving it.',
        'Only after successful administrative verification may the applicable entitlement be activated, which may include account onboarding, verified status, subscription access, access passes, listing activation, profile visibility, or another service associated with the approved payment.',
        'Nhaav may reject payment submissions where the information provided is incomplete, inconsistent, duplicated, invalid, fraudulent, altered, or cannot be independently verified.',
        'Users are responsible for ensuring that they use the correct payment instructions provided through official Nhaav channels before making an external transfer.',
        'Nhaav is not responsible for payments voluntarily made by a user to an incorrect or unauthorised bank account, including where the user fails to independently verify the payment instructions before transferring funds.',
      ],
    },
    {
      title: 'Platform Content',
      paragraphs: [
        'All information, text, graphics, logos, designs, software, documentation, photographs, videos, trademarks, interfaces, and other materials made available through the Platform (collectively, the \u201cContent\u201d) are provided for general informational and business-use purposes.',
        'While Nhaav may make reasonable efforts to maintain accurate and useful Content, we do not warrant that the Content is always accurate, complete, current, reliable, suitable, or error-free.',
        'Content submitted by users or third parties remains the responsibility of the person or entity that submitted it.',
        'Nhaav may modify, remove, suspend, or restrict access to Content where it considers this necessary or appropriate.',
      ],
    },
    {
      title: 'Third-Party and External Links',
      paragraphs: [
        'The Platform may contain links, references, or integrations to websites, services, resources, or platforms operated by third parties.',
        'Nhaav does not control and is not responsible for the availability, security, accuracy, content, policies, products, services, or practices of third-party websites or services.',
        'Accessing third-party websites or services is at your own risk and may be subject to the third party\u2019s separate terms and privacy policies.',
      ],
    },
    {
      title: 'Disclaimer of Warranties',
      paragraphs: [
        'To the maximum extent permitted by applicable law, the Platform and its Content are provided on an \u201cas is\u201d and \u201cas available\u201d basis.',
        'Nhaav makes no representation or warranty, express or implied, regarding:',
      ],
      points: [
        'the accuracy, completeness, reliability, validity, or suitability of the Platform or its Content;',
        'the availability, continuity, or uninterrupted operation of the Platform;',
        'the suitability of the Platform for any particular business purpose;',
        'the accuracy or reliability of information supplied by users or third parties;',
        'the quality, legality, safety, availability, performance, or suitability of any product or service offered by a Platform user;',
        'the outcome of any business relationship, procurement request, quotation, or transaction conducted as a result of using the Platform; or',
        'the Platform or any linked third-party service being completely free from errors, interruptions, malware, viruses, or other harmful components.',
      ],
      afterPoints: ['You use the Platform and rely on its Content at your own risk.'],
    },
    {
      title: 'Limitation of Liability',
      paragraphs: [
        'To the maximum extent permitted by applicable law, Nhaav and its owners, directors, officers, employees, representatives, contractors, and service providers shall not be liable for any direct, indirect, incidental, special, consequential, exemplary, or other loss or damage arising from or relating to:',
      ],
      points: [
        'your access to or use of the Platform;',
        'your inability to access or use the Platform;',
        'reliance on Platform Content;',
        'information supplied by another user or third party;',
        'communications or interactions with other Platform users;',
        'procurement requests, quotations, transactions, contracts, external payments, or business relationships between users;',
        'loss of business, revenue, profits, opportunities, goodwill, data, or anticipated savings; or',
        'unauthorised access, interruption, delay, error, omission, technical failure, or other event affecting the Platform,',
      ],
      afterPoints: [
        'except to the extent that such liability cannot lawfully be excluded or limited.',
        'Nothing in these Terms is intended to exclude or limit any liability that cannot legally be excluded or limited under applicable law.',
      ],
    },
    {
      title: 'Acceptable Use and Misuse',
      paragraphs: ['You must use the Platform only for lawful and legitimate business purposes.', 'You must not:'],
      points: [
        'misuse, interfere with, disrupt, damage, or attempt to gain unauthorised access to the Platform;',
        'impersonate another person or entity;',
        'submit false, fraudulent, misleading, or manipulated information or documentation;',
        'upload malicious code, malware, or harmful material;',
        'attempt to circumvent authentication, access controls, verification requirements, subscription restrictions, or other security measures;',
        'scrape, harvest, copy, reproduce, redistribute, sell, or commercially exploit Platform data or Content without appropriate authorisation;',
        'use information obtained through the Platform for unlawful purposes or to harass, defraud, deceive, or harm another party; or',
        'use the Platform in a manner that violates applicable law or the rights of Nhaav or another person.',
      ],
      afterPoints: [
        'Nhaav may suspend, restrict, or terminate access where it reasonably believes that a user has violated these Terms or otherwise poses a security, legal, compliance, or operational risk.',
      ],
    },
    {
      title: 'Intellectual Property and Copyright',
      paragraphs: [
        'Unless otherwise stated, the Platform and its original Content, including its software, design, branding, logos, text, graphics, layouts, and other materials, are owned by or licensed to Nhaav and are protected by applicable intellectual property and copyright laws.',
        'You may access and use the Platform for its intended business purposes.',
        'You may not reproduce, copy, modify, distribute, sell, publish, commercially exploit, reverse engineer, or otherwise use Nhaav\u2019s proprietary Content or intellectual property without prior written permission, except where such use is expressly permitted by applicable law.',
        'Where Content or information is supplied by a third party, the relevant intellectual property rights remain with that third party.',
      ],
    },
    {
      title: 'Personal Data and Privacy',
      paragraphs: [
        'Nhaav may collect, process, store, and use personal and business information provided through the Platform, including information supplied when:',
      ],
      points: [
        'creating or managing an account;',
        'creating or updating a company profile;',
        'submitting verification or KYC-related information;',
        'uploading supporting documents;',
        'submitting or verifying payment information;',
        'submitting procurement or service requests;',
        'responding to requests or quotations;',
        'contacting Nhaav or requesting support; or',
        'otherwise using or interacting with the Platform.',
      ],
      afterPoints: [
        'Such information may be used for account management, identity and company verification, onboarding, payment verification, security, fraud prevention, Platform operations, customer support, communications, compliance, and provision and improvement of Nhaav\u2019s services.',
        'Where necessary for these purposes, information may be disclosed to authorised service providers, verification providers, technology providers, professional advisers, regulators, government authorities, or other parties where disclosure is permitted or required by applicable law.',
        'Nhaav will handle personal information in accordance with its applicable privacy practices and policies and applicable data-protection laws.',
      ],
    },
    {
      title: 'Confidentiality of User-Submitted Information',
      paragraphs: [
        'Users should not submit information to the Platform that they are not authorised to disclose.',
        'Where documents or information are submitted for verification, onboarding, procurement, or other Platform purposes, Nhaav may process and retain such information as reasonably necessary to provide the relevant service, maintain records, comply with legal obligations, prevent fraud, resolve disputes, and protect the Platform.',
        'Users remain responsible for ensuring that they have the necessary rights and permissions to provide information or documents relating to their company, employees, customers, counterparties, or other individuals.',
      ],
    },
    {
      title: 'Availability and Technical Interruptions',
      paragraphs: [
        'Nhaav may modify, suspend, restrict, or discontinue any part of the Platform, temporarily or permanently, for maintenance, security, operational, technical, legal, or business reasons.',
        'Nhaav does not guarantee uninterrupted or error-free availability of the Platform.',
      ],
    },
    {
      title: 'Suspension and Termination',
      paragraphs: [
        'Nhaav may suspend or terminate an account or restrict access to the Platform where there is a breach of these Terms, suspected fraud or misuse, security concerns, inaccurate or misleading information, failure to satisfy applicable verification requirements, non-payment of applicable fees, or other legitimate operational or legal reasons.',
        'Termination or suspension does not affect rights or obligations that accrued before termination.',
      ],
    },
    {
      title: 'Governing Law',
      paragraphs: [
        'These Terms shall be governed by and interpreted in accordance with the laws applicable to Nhaav and its operating entity, subject to any mandatory rights or protections available to users under applicable law.',
        'Any dispute arising from or relating to these Terms or the use of the Platform shall be subject to the jurisdiction of the courts or dispute-resolution mechanisms applicable to the relevant Nhaav operating entity.',
      ],
    },
    {
      title: 'Contact',
      paragraphs: [
        'Questions regarding these Terms, privacy, verification, payments, or Platform use may be directed to Nhaav through the official contact channels provided on the Platform.',
      ],
      afterPoints: [
        'By continuing to access or use Nhaav, you acknowledge that you have read and agreed to these Terms.',
      ],
    },
  ],
};
